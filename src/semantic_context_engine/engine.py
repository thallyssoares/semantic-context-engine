from __future__ import annotations

from typing import Callable, Dict, Optional

from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.base import Source
from semantic_context_engine.enrichment import StructuredLLM
from semantic_context_engine.domain_contracts import SyncReportContract


class SemanticEngine:
    """Motor principal da semantic layer.

    Orquestra: source -> normalization -> diff -> registry -> publish.
    Critérios de aceite do Incremento 1 são validados neste método.
    """

    def __init__(
        self,
        config: SemanticConfig,
        registry: Registry | None = None,
        source: Source | None = None,
        llm: StructuredLLM | None = None,
        *,
        enrichment_llm: StructuredLLM | None = None,
        relations_llm: StructuredLLM | None | bool = None,
        sample_transform: Callable[[str, str, object], object] | None = None,
    ):
        self.config = config
        self.llm = llm
        self.enrichment_llm = enrichment_llm if enrichment_llm is not None else llm
        # False explicitly selects deterministic-only relationship compilation.
        selected_relations_llm = llm if relations_llm is None else relations_llm
        if selected_relations_llm is True:
            raise TypeError("relations_llm must be a StructuredLLM, None, or False")
        self.relations_llm = None if selected_relations_llm is False else selected_relations_llm
        self.sample_transform = sample_transform
        from semantic_context_engine.composition import compose_components

        self.source, self._registry = compose_components(config, registry=registry, source=source)

    def sync(
        self,
        publish: bool = False,
        enrich: bool = False,
        relations: bool = False,
        recompute_relations: bool = False,
        expected_baseline=None,
        recompile: bool = False,
        fail_fast: bool = False,
    ) -> Dict:
        """Executa um sync completo.

        Critérios Incremento 1:
        - 1.1: first sync, no active, publish=False -> dry_run, tudo em added, nenhum ponteiro criado
        - 1.2: dois syncs seguidos com publish -> 2nd = no_changes, active continua 1st (idempotência)
        - 1.3: objeto novo após publicar -> added=[novo], a/b com discovered_at original
        - 1.4: objeto inexistente/sem permissao -> failed, nao publica, ativo intacto
        - 1.5: leitura DDL negada -> ddl_unavailable, sync continua
        - 1.10: publish de versao existente -> FileExistsError, ponteiro nao muda (imutabilidade)
        - 1.11: activate v1 depois de v2/versao inexistente -> ativo = v1 / erro (rollback)
        """
        from semantic_context_engine.compiler import StructuralCompiler

        if not isinstance(fail_fast, bool):
            raise ValueError("fail_fast must be a boolean")

        compiled = StructuralCompiler(
            config=self.config,
            source=self.source,
            registry=self._registry,
            failure_report=self._failure_report,
            first_sync_report=self._first_sync_report,
            subsequent_sync_report=self._subsequent_sync_report,
        ).compile(publish=publish, expected_baseline=expected_baseline)
        if "early_report" in compiled:
            return self._validated_report(compiled["early_report"])
        baseline_pointer = compiled["baseline_pointer"]
        baseline = compiled["baseline"]
        override_revision = compiled["override_revision"]
        snapshots_objects = compiled["snapshots_objects"]
        ddl_unavailable = compiled["ddl_unavailable"]
        candidate = compiled["candidate"]
        registry = compiled["registry"]
        report = compiled["report"]

        from semantic_context_engine.pipeline import SemanticPipeline, RelationPipeline

        if not isinstance(recompile, bool):
            raise ValueError("recompile must be a boolean")
        if recompile:
            enrich = True

        semantic_state = SemanticPipeline(
            config=self.config,
            source=self.source,
            llm=self.enrichment_llm,
            sample_transform=self.sample_transform,
        ).process(
            registry,
            baseline,
            candidate,
            report,
            snapshots_objects,
            enrich,
            relations,
            recompute_relations,
            publish,
            recompile,
            fail_fast,
        )
        if "early_report" in semantic_state:
            return self._validated_report(semantic_state["early_report"])
        semantic_data = semantic_state["semantic_data"]
        enrichment_report = semantic_state["enrichment_report"]
        report = semantic_state["report"]
        relation_state = RelationPipeline(
            config=self.config, source=self.source, llm=self.relations_llm
        ).process(
            registry,
            baseline,
            candidate,
            report,
            snapshots_objects,
            semantic_data,
            relations,
            recompute_relations,
        )
        if "early_report" in relation_state:
            return self._validated_report(relation_state["early_report"])
        semantic_data = relation_state["semantic_data"]
        report = relation_state["report"]

        # DDL access is best-effort: retain valid metadata and explicitly report
        # which objects lack DDL, including the connector's original reason.
        report["ddl_unavailable"] = ddl_unavailable

        from semantic_context_engine.publication import publish_or_report

        return self._validated_report(
            publish_or_report(
                self._registry,
                candidate,
                semantic_data,
                baseline_pointer,
                override_revision,
                report,
                ddl_unavailable,
                enrichment_report,
                publish,
            )
        )

    @staticmethod
    def _validated_report(report: Dict) -> Dict:
        """Validate the stable report core while retaining stage-specific keys."""
        return SyncReportContract.model_validate(report).model_dump(
            mode="python", exclude_unset=True
        )

    def load_active(self):
        """Load the active structural snapshot for read-only runtime use."""
        return self._registry.load_active()

    def load_view(
        self,
        ttl_seconds: Optional[int] = None,
        *,
        scope=None,
        payload_budget_bytes: int = 65536,
    ):
        """Create a cached read-only catalog view for this namespace."""
        from semantic_context_engine.runtime import RuntimeView

        ttl = 600 if ttl_seconds is None else ttl_seconds
        return RuntimeView(
            self._registry.storage,
            self._registry.namespace,
            ttl_seconds=ttl,
            scope=scope,
            payload_budget_bytes=payload_budget_bytes,
        )

    def load_semantic(self) -> Dict:
        """Load the active generated semantic artifact, if one was published."""
        return self._registry.load_semantic()

    def _failure_report(self, message: str) -> Dict:
        """Return a consistent failure report without publishing a candidate."""
        baseline_version = None
        try:
            active = self._registry.load_active()
            baseline_version = active.version if active else None
        except Exception:
            pass
        return {
            "status": "failed",
            "baseline": baseline_version,
            "candidate": None,
            "added": [],
            "changed": {},
            "removed": [],
            "unchanged": [],
            "failed": {"source": message},
            "override_conflicts": [],
        }

    def _first_sync_report(self, candidate, publish: bool) -> Dict:
        """Sync inicial: sem baseline existente (1.1)."""
        report: Dict = {
            "status": "dry_run" if not publish else "published",
            "baseline": None,
            "candidate": candidate.version,
            "added": list(candidate.objects.keys()),
            "changed": {},
            "removed": [],
            "unchanged": [],
            "failed": {},
            "override_conflicts": [],
        }

        return report

    def _subsequent_sync_report(
        self,
        baseline,
        candidate,
        publish: bool,
    ) -> Dict:
        """Sync subsequente: compara com baseline (1.2, 1.3, etc.)."""
        from semantic_context_engine.diff import diff_structural

        diff = diff_structural(baseline, candidate)

        report: Dict = {
            "status": (
                "dry_run" if not publish and diff["status"] == "published" else diff["status"]
            ),
            "baseline": baseline.version,
            "candidate": candidate.version,
            "added": diff.get("added", []),
            "changed": diff.get("changed", {}),
            "removed": diff.get("removed", []),
            "unchanged": diff.get("unchanged", []),
            "failed": diff.get("failed", {}),
            "override_conflicts": [],
        }

        return report
