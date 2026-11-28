from __future__ import annotations

import json
import os
from typing import Dict, List, Optional, Tuple

from semantic_layer.models import (
    ObjectSnapshot,
    Overrides,
    RelationshipOverride,
    ReviewStatus,
    ColumnMeta,
)
from semantic_layer.normalization import normalize_object_metadata
from semantic_layer.diff import diff_structural
from semantic_layer.sources.fake import FakeSource
from semantic_layer.registry import LocalStorage, Registry


class SemanticConfig:
    """Modelo de configuração da semantic layer - versões simplificada."""

    def __init__(self, raw: dict):
        self.namespace: str = raw.get("namespace", "demo")
        source_cfg: dict = raw.get("source", {})

        # source type
        self.source_type: str = source_cfg.get("type", "fake")

        # Build the source instance based on type
        source_name = source_cfg.get("type", "fake")
        if source_name == "fake":
            self.source = FakeSource()
        elif source_name == "custom":
            # Custom source must be injected via SemanticEngine(source=...)
            # O engine levantará ValueError se source não for instanciado corretamente
            self.source = None  # type: ignore[assignment]
        else:
            raise ValueError(
                f"Source type '{source_name}' not supported. "
                f"Use 'fake', 'custom' (injeção via engine), or add a concrete connector."
            )

        # Store storage configuration from source section or root-level (moved by load_config)
        # Define storage_uri com default documentado; se vazio/none, usa fallback seguro
        raw_storage = raw.get("storage", source_cfg.get("storage"))
        if raw_storage and isinstance(raw_storage, dict):
            self.storage_uri: str = raw_storage.get("uri", "~/.semantic_layer")
        else:
            # Sem configuração de storage -> fallback seguro (padrão demo)
            self.storage_uri: str = "~/.semantic_layer"

        # Parse objects allowlist - keys from objects
        # The raw dict may have objects directly under namespace, or under source.objects (from YAML parser)
        objects = raw.get("objects", raw.get("source", {}).get("objects", []))
        # Ensure it's a list
        if isinstance(objects, list):
            # objects is a list of dicts from YAML parser: each has "key", "fqn", "description", "hint"
            self.object_keys: Tuple[str, ...] = tuple(
                o.get("key", "") for o in objects if isinstance(o, dict)
            )
        else:
            self.object_keys: Tuple[str, ...] = ()

    @property
    def all_fqns(self) -> Tuple[str, ...]:
        return self.source.all_fqns()


def _parse_yaml_simple(text: str) -> dict:
    """Parse the documented YAML config shape, including nested lists."""
    import yaml

    parsed = yaml.safe_load(text)
    return parsed if isinstance(parsed, dict) else {}


def load_config(config_path: str) -> "SemanticConfig":
    """Carrega configuração a partir de um arquivo (JSON ou YAML simplificado)."""
    if not os.path.exists(config_path):
        raw: dict = {}
    else:
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except json.JSONDecodeError:
            # Fall back to simple YAML-like parser
            with open(config_path, "r", encoding="utf-8") as f:
                raw = _parse_yaml_simple(f.read())

    return SemanticConfig(raw)


class SemanticEngine:
    """Motor principal da semantic layer.

    Orquestra: source -> normalization -> diff -> registry -> publish.
    Critérios de aceite do Incremento 1 são validados neste método.
    """

    def __init__(self, config: SemanticConfig, registry=None, source=None):
        self.config = config
        # Use injected source or fall back to config source_type
        if source is not None:
            self.source = source
        elif config.source_type == "fake":
            self.source = FakeSource()
        else:
            # Unknown source type: fail clearly instead of silent fallback
            raise ValueError(
                f"Source type '{config.source_type}' not supported. "
                f"Use 'fake' or inject a custom Source instance via SemanticEngine(config, source=custom_source)."
            )

        # Use injected registry or lazy-initialize with config storage URI
        if registry is not None:
            self._registry = registry
        else:
            # Create registry using storage URI from config, falling back to default
            uri = getattr(self.config, 'storage_uri', '~/.semantic_layer')
            import os
            from semantic_layer.registry import LocalStorage, Registry as _Registry
            storage = LocalStorage(os.path.expanduser(uri))
            self._registry = _Registry(storage, self.config.namespace)

    def sync(self, publish: bool = False) -> Dict:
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
        # 1. Carregar allowlist e descrever objetos (apenas keys da allowlist)
        allowlist = self.config.object_keys
        if allowlist:
            raw_objects = self.source.describe_many(list(allowlist))
            # A source that silently omits a requested key must not produce a
            # seemingly successful partial catalog.
            missing_keys = set(allowlist) - set(raw_objects)
        else:
            raw_objects = self.source.describe_many()
            missing_keys = set()

        # 2. Normalizar cada objeto
        snapshots_objects: Dict[str, ObjectSnapshot] = {}
        # Chaves da allowlist que faltam no description do source
        missing_keys: Set[str] = set()
        for key in (allowlist or []):
            if key not in raw_objects:
                missing_keys.add(key)

        # Separar missing keys que estavam no baseline (remoção) de ones que sao realmente novos (falha).
# A distincao considera se a key ainda esta no object_keys do config:
# - se object_keys NÃO inclui a key -> e remocao intencional (teste 1.3)
# - se object_keys INCLUI a key -> e falha de source incompleta (teste 1.6)
        removed_via_missing: Set[str] = set()
        truly_missing_keys: Set[str] = set()
        object_keys_set = set(self.config.object_keys) if self.config.object_keys else set()
        for key in sorted(missing_keys):
            in_object_keys = key in object_keys_set
            baseline_obj = None
            try:
                base_registry = self._registry
                base_baseline = base_registry.load_active()
                baseline_obj = base_baseline.objects.get(key) if base_baseline else None
            except Exception:
                baseline_obj = None
            if baseline_obj is not None and not in_object_keys:
                removed_via_missing.add(key)
            else:
                truly_missing_keys.add(key)

        # Initialize failed dict for truly missing keys and normalization errors
        failed: Dict[str, str] = {}
        for key in truly_missing_keys:
            failed[key] = "Allowlisted object was not found in source"

        for key, raw in raw_objects.items():
            try:
                obj = normalize_object_metadata(raw)
                snapshots_objects[key] = obj
            except Exception as e:
                failed[key] = str(e)

        # 3. Construir candidate snapshot
        from semantic_layer.models import StructuralSnapshot as SS

        candidate = SS(
            version=__import__('datetime').datetime.now(
                __import__('datetime').timezone.utc
            ).strftime("%Y%m%dT%H%M%S.%fZ"),
            objects=snapshots_objects,
        )

        # 4. Carregar baseline (ativo atual)
        registry = self._registry
        baseline = registry.load_active()

        # 5. Calcular diff e report
        if not baseline:
            report = self._first_sync_report(candidate, publish=publish)
        else:
            report = self._subsequent_sync_report(baseline, candidate, publish=publish)

        # Update report with removal info for keys that were in baseline but missing from source
        for key in removed_via_missing:
            if key in report.get("removed", []):
                pass  # already there
            else:
                report.setdefault("removed", []).append(key)
        # Report truly missing keys in failed
        for key in truly_missing_keys:
            failed[key] = "Allowlisted object was not found in source"

        # Never publish an incomplete candidate after a missing or invalid
        # allowlisted object. Only treat as failure if there are truly missing keys
        # (not previously active ones that are being removed).
        if truly_missing_keys:
            report["status"] = "failed"
            report.setdefault("failed", {}).update(failed)
            return report

        # 6. Publicar se solicitado (APENAS UMA VEZ, após o report ser gerado)
        if publish:
            # Usa o registry injetado via _registry (já criado no __init__ se não houvesse injeção)
            registry = self._registry
            publish_report = registry.publish(candidate)
            # Merge reports: prefer report values, override with publish_report where available
            merged = {
                "status": publish_report.get("status", report.get("status", "unknown")),
                "baseline": publish_report.get("baseline", report.get("baseline")),
                "candidate": publish_report.get("candidate", report.get("candidate")),
                "added": publish_report.get("added", report.get("added", [])),
                "changed": publish_report.get("changed", report.get("changed", {})),
                "removed": publish_report.get("removed", report.get("removed", [])),
                "unchanged": publish_report.get("unchanged", report.get("unchanged", [])),
                "failed": publish_report.get("failed", report.get("failed", {})),
                "override_conflicts": publish_report.get(
                    "override_conflicts", report.get("override_conflicts", [])
                ),
            }
            return merged

        return report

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
        self, baseline, candidate, publish: bool,
    ) -> Dict:
        """Sync subsequente: compara com baseline (1.2, 1.3, etc.)."""
        from semantic_layer.diff import diff_structural

        diff = diff_structural(baseline, candidate)

        report: Dict = {
            "status": diff["status"],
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
