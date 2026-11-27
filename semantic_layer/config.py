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
        else:
            # For unknown source types, default to FakeSource
            # (Snowflake/GCS connectors would be added later)
            self.source = FakeSource()

        # Store storage configuration from source section or root-level (moved by load_config)
        self.storage_uri: str = source_cfg.get("storage", {}).get("uri", "~/.semantic_layer") if isinstance(source_cfg.get("storage"), dict) else ""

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
    """Minimal YAML parser for the semantic layer config format.

    Handles the specific format used in examples/demo/semantic.yaml:

      namespace: demo
      source:
        type: fake
        objects:
          - key: vendas_diarias
            fqn: DEMO.GOLD.VW_VENDAS_DIARIAS
            description: "Vendas por dia, loja e produto"
            hint: "Use para receita e unidades"
        storage:
          type: local
          uri: ~/.semantic_layer/demo

    Returns a dict matching the structure expected by SemanticConfig.
    """
    lines = text.split("\n")
    result: Dict = {
        "namespace": "demo",
        "source": {
            "type": "fake",
            "objects": [],
            "storage": {},
        },
    }

    # Section stack: tracks nesting hierarchy
    # Each entry: (section_name, indent_at_which_it_was_entered)
    section_stack: List[Tuple[str, int]] = [("root", -1)]

    current_object: Optional[Dict] = None

    for line in lines:
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        content = stripped.strip()

        if not content or content.startswith("#"):
            continue

        if ":" not in content:
            continue

        key, _, value = content.partition(":")
        key = key.strip()
        value = value.strip()

        # Determine current section based on indent relative to stack top
        current_section, stack_indent = section_stack[-1]

        # Pop stack if current indent is less than or equal to stack top indent
        while section_stack and indent <= stack_indent:
            section_stack.pop()
        if not section_stack:
            section_stack = [("root", -1)]

        current_section, stack_indent = section_stack[-1]

        # ---- Root level (indent 0) ----
        if current_section == "root" and indent == 0:
            if key == "namespace":
                result["namespace"] = value
            elif key == "source":
                section_stack.append(("source", indent))
            elif key == "objects":
                section_stack.append(("objects", indent))
            continue

        # ---- Source section ----
        if current_section == "source":
            if indent == 2 and key == "type":
                result["source"]["type"] = value
            elif indent == 2 and key == "objects":
                section_stack.append(("objects", indent))
            elif indent == 2 and key == "storage":
                section_stack.append(("storage", indent))
            continue

        # ---- Objects list section ----
        if current_section == "objects":
            # List items "- key: value" at indent 2 (YAML list item syntax)
            # The YAML format has "  - key: value" - the key parsed includes "- " prefix
            # We detect list items by looking for indent==2 with a key that starts with "-"
            if indent == 2 and key.startswith("-") and value:
                current_object = {"key": value}
                result["source"]["objects"].append(current_object)
                current_section = "object_properties"
            elif indent == 4 and current_object is not None:
                # Object properties: fqn, description, hint at indent 4
                if key == "fqn":
                    current_object["fqn"] = value
                elif key == "description":
                    current_object["description"] = value
                elif key == "hint":
                    current_object["hint"] = value
                # After a property, return to objects section for more items/properties
                current_section = "objects"
            continue

        # ---- Storage section - can be at root or under source ----
        if current_section == "storage":
            # Storage can be at root level (indent 0) or under source (indent 2)
            if indent == 0:
                # Root level: store directly in result (will be moved to source later)
                result["storage"][key] = value
            elif indent == 2:
                # Under source section
                result["source"]["storage"][key] = value
            continue

    return result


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

    # Move root-level storage into source.storage for compatibility
    if "storage" in raw and "source" in raw:
        raw.setdefault("source", {})["storage"] = raw.pop("storage")

    return SemanticConfig(raw)


class SemanticEngine:
    """Motor principal da semantic layer.

    Orquestra: source -> normalization -> diff -> registry -> publish.
    Critérios de aceite do Incremento 1 são validados neste método.
    """

    def __init__(self, config: SemanticConfig, registry=None):
        self.config = config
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
            raw_objects = self.config.source.describe_many(list(allowlist))
            # A source that silently omits a requested key must not produce a
            # seemingly successful partial catalog.
            missing_keys = set(allowlist) - set(raw_objects)
        else:
            raw_objects = self.config.source.describe_many()
            missing_keys = set()

        # 2. Normalizar cada objeto
        snapshots_objects: Dict[str, ObjectSnapshot] = {}
        failed: Dict[str, str] = {
            key: "Allowlisted object was not found in source"
            for key in sorted(missing_keys)
        }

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
            ).strftime("%Y%m%dT%H%M%SZ"),
            objects=snapshots_objects,
        )

        # 4. Carregar baseline (ativo atual)
        # Usa o registry injetado via _registry se disponível, senão já foi criado no __init__
        registry = self._registry
        baseline = registry.load_active()

        # 5. Calcular diff e report
        if not baseline:
            report = self._first_sync_report(candidate, publish=publish)
        else:
            report = self._subsequent_sync_report(baseline, candidate, publish=publish)

        # Never publish an incomplete candidate after a missing or invalid
        # allowlisted object. Keep the active snapshot intact and expose errors.
        if failed:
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
