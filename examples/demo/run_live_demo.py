"""Run the real SCE pipeline with a consumer-owned, already-built model.

No provider, credentials, or model factory is selected at import time. Direct
execution runs the canonical synthetic data with its deterministic test model;
applications call ``run_live_demo(llm=my_model)`` explicitly to use BYOL.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Type

import duckdb

from semantic_context_engine import MemoryStorage, Registry, SemanticEngine, load_view
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.errors import ProviderPermanentError
from semantic_context_engine.sources.duckdb import DuckDBSource

try:
    from .run_vertical import ReferenceDemoLLM, _create_reference_data, _reference_objects
except ImportError:  # Running this file directly from the examples/demo directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from run_vertical import ReferenceDemoLLM, _create_reference_data, _reference_objects


def _as_structured_llm(model: Any) -> Any:
    """Keep the core contract explicit while making the demo convenient for BaseChatModel.

    Strict, deterministic check order (no broad ``except`` that masks import or
    construction errors):

    1) ``None`` / ``False`` sentinel → return as‑is.
    2) If ``langchain_core`` is installed **and** *model* is an instance of
       ``langchain_core.language_models.chat_models.BaseChatModel`` → wrap with
       ``LangChainStructuredLLM`` (consumer‑owned model).
    3) Core ``StructuredLLM`` protocol (has ``.generate``) → return unchanged.
    4) Everything else → explicit ``TypeError``.

    The ``langchain_core`` import is guarded; when the extra is absent the check
    falls through to step 3 (core protocol) or step 4 (explicit error), never
    raising ``ImportError``.
    """
    if model is None or model is False:
        return model

    # 2) LangChain bridge – best‑effort, guarded import.
    try:
        from langchain_core.language_models.chat_models import BaseChatModel  # type: ignore

        if isinstance(model, BaseChatModel):
            from semantic_context_engine.integrations.langchain import LangChainStructuredLLM  # type: ignore

            return LangChainStructuredLLM(model)
    except ImportError:
        # langchain_core not installed – fall through to core protocol below.
        pass
    except Exception as exc:
        # Re‑raise unexpected import/build errors so they are not silently swallowed.
        raise

    # 3) Core StructuredLLM protocol (has ``.generate``, ``model_name``,
    #    ``prompt_version``) → return unchanged.
    if callable(getattr(model, "generate", None)):
        return model

    # 4) Incompatible object.
    raise TypeError(
        "Model must be None, False, a core StructuredLLM (with generate), "
        "or a consumer‑owned LangChain BaseChatModel (LangChain extra required)."
    )


def _model_stats(model: Any) -> dict[str, Any] | None:
    if model is None or model is False:
        return None
    stages = getattr(model, "stage_calls", None)
    if not isinstance(stages, dict):
        calls = getattr(model, "calls", [])
        stages = dict(Counter(calls)) if isinstance(calls, list) else {}
    calls = getattr(model, "request_count", None)
    if not isinstance(calls, int):
        calls = sum(stages.values())
    usage = getattr(model, "usage_totals", {})
    if not isinstance(usage, dict):
        usage = {}
    latency = getattr(model, "total_duration_seconds", 0.0)
    return {
        "provider": getattr(model, "provider_name", type(model).__name__),
        "model": getattr(model, "model_name", "unknown"),
        "calls": calls,
        "stage_calls": dict(stages),
        "token_usage": dict(usage),
        "latency_seconds": latency if isinstance(latency, (int, float)) else None,
        "retries": getattr(model, "retry_count", 0),
    }


def _json_number(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def run_live_demo(
    llm: Any = None,
    *,
    sampling_enabled: bool = False,
    enrichment_llm: Any = None,
    relations_llm: Any = None,
    sample_transform: Callable[[str, str, object], object] | None = None,
) -> dict[str, Any]:
    """Compile the canonical synthetic catalog using an explicitly supplied model.

    ``llm`` may be a provider‑neutral SCE ``StructuredLLM`` or an already
    instantiated LangChain ``BaseChatModel``. The LangChain extra is imported
    only when the latter is passed. Stage‑specific instances override the
    shared ``llm``. ``sample_transform`` is applied before opted‑in samples
    enter the model context. No model is created or invoked until this function
    is called.
    """
    if not isinstance(sampling_enabled, bool):
        raise TypeError("sampling_enabled must be a boolean")
    shared_model = _as_structured_llm(llm)
    semantic_model = (
        _as_structured_llm(enrichment_llm) if enrichment_llm is not None else shared_model
    )
    if relations_llm is False:
        relationship_model = False
    else:
        relationship_model = (
            _as_structured_llm(relations_llm) if relations_llm is not None else shared_model
        )
    if semantic_model is None:
        raise ValueError("Pass llm or enrichment_llm to compile semantic entities")

    connection = duckdb.connect(":memory:")
    _create_reference_data(connection)
    objects = _reference_objects()
    namespace = "byol_live_demo"
    sampling = {"enabled": False}
    if sampling_enabled:
        sampling = {
            "enabled": True,
            "mode": "rows",
            "max_rows_per_object": 2,
            "max_values_per_column": 2,
            "max_payload_bytes": 2048,
            "max_value_bytes": 64,
            "max_queries_per_run": 4,
            "allowed_columns": {
                "sales": ["channel", "revenue"],
                "stores": ["region"],
                "monthly_targets": ["target"],
                "events": ["event_type"],
            },
        }
    config = SemanticConfig(
        {
            "namespace": namespace,
            "source": {"type": "duckdb"},
            "objects": objects,
            "storage": {"uri": "memory://"},
            "relations": {
                "max_pairs_per_run": 20,
                "query_budget_per_pair": 4,
                "min_match_rate": 0.2,
            },
            "enrichment": {
                "query_budget_per_object": 2,
                "formula_query_budget_per_object": 4,
                "discriminator_query_budget_per_object": 1,
                "hierarchy_query_budget_per_object": 6,
                "sampling": sampling,
            },
        }
    )
    registry = Registry(MemoryStorage(), namespace)
    source = DuckDBSource(connection, objects)
    engine = SemanticEngine(
        config,
        registry=registry,
        source=source,
        llm=shared_model,
        enrichment_llm=semantic_model,
        relations_llm=relationship_model,
        sample_transform=sample_transform,
    )
    connection_open = True
    try:
        report = engine.sync(publish=True, enrich=True, relations=True)
        semantic = registry.load_semantic() if report.get("status") == "published" else {}
        targets = connection.execute(
            "SELECT (SELECT sum(t.target) FROM sales s JOIN monthly_targets t "
            "ON date_trunc('month', s.day) = t.month AND s.store_id = t.store_id), "
            "(SELECT sum(t.target) FROM (SELECT date_trunc('month', day) AS month, store_id, "
            "sum(revenue) AS revenue FROM sales GROUP BY 1, 2) s JOIN monthly_targets t "
            "ON s.month = t.month AND s.store_id = t.store_id), "
            "(SELECT sum(target) FROM monthly_targets)"
        ).fetchone()
        connection.close()
        connection_open = False
        runtime = load_view(registry.storage, namespace).as_tool()(["sales"])
        enrichment_report = report.get("enrichment", {})
        sample_rows = enrichment_report.get("sampling", {})
        outcomes = [
            {
                "source": row.get("source"),
                "target": row.get("target"),
                "type": row.get("type"),
                "verdict": row.get("verdict"),
                "served": row.get("served", False),
            }
            for row in semantic.get("relationships", [])
            if isinstance(row, dict)
        ]
        models = {
            "shared": _model_stats(shared_model) if shared_model is not None else None,
            "enrichment": (
                None if semantic_model is shared_model else _model_stats(semantic_model)
            ),
            "relationships": (
                None if relationship_model is shared_model else _model_stats(relationship_model)
            ),
            "routing": {
                "enrichment": "shared" if semantic_model is shared_model else "enrichment",
                "relationships": (
                    "deterministic"
                    if relationship_model is False or relationship_model is None
                    else "shared"
                    if relationship_model is shared_model
                    else "relationships"
                ),
            },
        }
        return {
            "publication_status": report.get("status"),
            "failure": report.get("failed") or report.get("enrichment_failed"),
            "catalog_version": runtime.get("catalog_version"),
            "runtime_status": runtime.get("status"),
            "runtime_available": runtime.get("data", {}).get("disponivel"),
            "object_count": len(semantic.get("entities", {})),
            "relationship_outcomes": outcomes,
            "target_join_outcomes": {
                "naive_join": _json_number(targets[0]),
                "preaggregated_join": _json_number(targets[1]),
                "reference": _json_number(targets[2]),
            },
            "sampling": {
                "enabled": sampling_enabled,
                "objects": {
                    key: {
                        "status": result.get("status"),
                        "queries": result.get("queries", 0),
                        "payload_bytes": result.get("payload_bytes", 0),
                    }
                    for key, result in sample_rows.items()
                },
            },
            "models": models,
        }
    finally:
        if connection_open:
            connection.close()


if __name__ == "__main__":
    print(json.dumps(run_live_demo(llm=ReferenceDemoLLM()), indent=2))
