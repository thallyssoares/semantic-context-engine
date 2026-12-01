from __future__ import annotations

import os
import json
import re
from typing import Dict, List, Tuple

from semantic_context_engine.sources.fake import FakeSource
from semantic_context_engine.domain_contracts import SemanticConfigContract
from semantic_context_engine.errors import ConfigurationError
from pydantic import ValidationError as PydanticValidationError


class SemanticConfig:
    """Modelo de configuração da semantic layer - versões simplificada."""

    def __init__(self, raw: dict):
        if not isinstance(raw, dict):
            raise ValueError("Configuration must be a mapping")
        self.namespace: str = raw.get("namespace", "")
        if not isinstance(self.namespace, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]+", self.namespace
        ):
            raise ValueError(
                "Configuration requires a valid namespace (letters, numbers, '_' or '-')"
            )
        source_cfg: dict = raw.get("source", {})
        if not isinstance(source_cfg, dict) or not source_cfg.get("type"):
            raise ValueError("Configuration requires an explicit source.type")

        # source type
        self.source_type: str = source_cfg["type"]

        # Build the source instance based on type
        source_name = source_cfg["type"]
        if source_name == "fake":
            self.source = FakeSource()
        elif source_name == "custom":
            # Custom source must be injected via SemanticEngine(source=...)
            # O engine levantará ValueError se source não for instanciado corretamente
            self.source = None  # type: ignore[assignment]
        elif source_name == "duckdb":
            # Connection ownership stays with the application; inject its source.
            self.source = None  # type: ignore[assignment]
        else:
            raise ConfigurationError(
                "Unsupported source type. Use 'fake', 'custom' or 'duckdb' (injected via engine)."
            )

        # Storage must be explicit: do not create a catalog in an implicit home directory.
        raw_storage = raw.get("storage", source_cfg.get("storage"))
        if (
            not isinstance(raw_storage, dict)
            or not isinstance(raw_storage.get("uri"), str)
            or not raw_storage["uri"].strip()
        ):
            raise ValueError("Configuration requires an explicit storage.uri")
        self.storage_uri: str = raw_storage["uri"].strip()

        # Parse objects allowlist - keys from objects
        # The raw dict may have objects directly under namespace, or under source.objects (from YAML parser)
        objects = raw.get("objects", source_cfg.get("objects"))
        if not isinstance(objects, list) or not objects:
            raise ValueError("Configuration requires a non-empty explicit objects allowlist")
        keys: List[str] = []
        self.object_fqns: Dict[str, str] = {}
        for item in objects:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("key"), str)
                or not item["key"].strip()
            ):
                raise ValueError("Each allowlisted object requires a non-empty canonical key")
            if not isinstance(item.get("fqn"), str) or not item["fqn"].strip():
                raise ValueError(f"Allowlisted object {item['key']!r} requires a non-empty fqn")
            key = item["key"].strip()
            if key in keys:
                raise ValueError(f"Duplicate object key in allowlist: {key}")
            keys.append(key)
            self.object_fqns[key] = item["fqn"].strip()
        self.object_keys = tuple(keys)
        enrichment_cfg = raw.get("enrichment", {})
        if not isinstance(enrichment_cfg, dict):
            raise ValueError("Configuration enrichment must be a mapping")
        query_budget = enrichment_cfg.get("query_budget_per_object", 2)
        if isinstance(query_budget, bool) or not isinstance(query_budget, int) or query_budget < 0:
            raise ValueError("enrichment.query_budget_per_object must be a non-negative integer")
        self.enrichment_query_budget = query_budget
        hierarchy_budget = enrichment_cfg.get("hierarchy_query_budget_per_object", 0)
        if (
            isinstance(hierarchy_budget, bool)
            or not isinstance(hierarchy_budget, int)
            or not 0 <= hierarchy_budget <= 64
        ):
            raise ValueError(
                "enrichment.hierarchy_query_budget_per_object must be an integer from 0 to 64"
            )
        self.hierarchy_query_budget = hierarchy_budget
        formula_budget = enrichment_cfg.get("formula_query_budget_per_object", 4)
        if (
            isinstance(formula_budget, bool)
            or not isinstance(formula_budget, int)
            or not 0 <= formula_budget <= 64
        ):
            raise ValueError(
                "enrichment.formula_query_budget_per_object must be an integer from 0 to 64"
            )
        self.formula_query_budget = formula_budget
        discriminator_budget = enrichment_cfg.get("discriminator_query_budget_per_object", 0)
        if (
            isinstance(discriminator_budget, bool)
            or not isinstance(discriminator_budget, int)
            or not 0 <= discriminator_budget <= 64
        ):
            raise ValueError(
                "enrichment.discriminator_query_budget_per_object must be an integer from 0 to 64"
            )
        self.discriminator_query_budget = discriminator_budget
        self.sampling = enrichment_cfg.get("sampling", {})
        if not isinstance(self.sampling, dict):
            raise ValueError("enrichment.sampling must be a mapping")
        self.sampling_enabled = self.sampling.get("enabled", False)
        self.sampling_mode = self.sampling.get("mode", "rows")
        self.sampling_max_rows = self.sampling.get("max_rows_per_object", 5)
        self.sampling_max_values = self.sampling.get("max_values_per_column", 5)
        self.sampling_max_payload_bytes = self.sampling.get("max_payload_bytes", 8192)
        self.sampling_max_value_bytes = self.sampling.get("max_value_bytes", 256)
        self.sampling_max_queries = self.sampling.get("max_queries_per_run", 0)
        self.sampling_allowed_columns = self.sampling.get("allowed_columns", {})
        self.profiling = enrichment_cfg.get("profiling", {})
        if not isinstance(self.profiling, dict):
            raise ValueError("enrichment.profiling must be a mapping")
        relations_cfg = raw.get("relations", {})
        if not isinstance(relations_cfg, dict):
            raise ValueError("Configuration relations must be a mapping")
        self.relation_min_match_rate = relations_cfg.get("min_match_rate", 0.5)
        if (
            isinstance(self.relation_min_match_rate, bool)
            or not isinstance(self.relation_min_match_rate, (int, float))
            or not 0 <= self.relation_min_match_rate <= 1
        ):
            raise ValueError("relations.min_match_rate must be between 0 and 1")
        self.relation_query_budget_per_pair = relations_cfg.get("query_budget_per_pair", 1)
        if (
            isinstance(self.relation_query_budget_per_pair, bool)
            or not isinstance(self.relation_query_budget_per_pair, int)
            or self.relation_query_budget_per_pair < 0
        ):
            raise ValueError("relations.query_budget_per_pair must be a non-negative integer")
        self.relation_max_pairs = relations_cfg.get("max_pairs_per_run", 50)
        if (
            isinstance(self.relation_max_pairs, bool)
            or not isinstance(self.relation_max_pairs, int)
            or self.relation_max_pairs < 0
        ):
            raise ValueError("relations.max_pairs_per_run must be a non-negative integer")
        try:
            SemanticConfigContract.model_validate(raw)
        except PydanticValidationError as exc:
            raise ConfigurationError(
                "Configuration contains unsupported fields or invalid field types"
            ) from exc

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
    if not os.path.isfile(config_path):
        raise FileNotFoundError(f"Configuration file not found: {config_path}")
    with open(config_path, "r", encoding="utf-8") as f:
        text = f.read()
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        raw = _parse_yaml_simple(text)
    if not raw:
        raise ValueError("Configuration file is empty or invalid")

    return SemanticConfig(raw)


def __getattr__(name: str):
    """Resolve the former config-module engine import without an import cycle."""
    if name == "SemanticEngine":
        from semantic_context_engine.engine import SemanticEngine

        return SemanticEngine
    raise AttributeError(name)
