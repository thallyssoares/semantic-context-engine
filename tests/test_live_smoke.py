"""Provider-independent full compile smoke; entirely skipped without explicit opt-in."""

import importlib
import json
import os

import duckdb
import pytest

from semantic_context_engine import MemoryStorage, Registry, SemanticEngine
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.integrations.langchain import LangChainStructuredLLM
from semantic_context_engine.runtime import RuntimeView
from semantic_context_engine.sources.duckdb import DuckDBSource


def _configured_model():
    factory_ref = os.environ.get(
        "SCE_LANGCHAIN_MODEL_FACTORY", "langchain_openrouter:ChatOpenRouter"
    )
    module_name, separator, attribute = factory_ref.partition(":")
    if not separator:
        raise ValueError("SCE_LANGCHAIN_MODEL_FACTORY must use module:callable syntax")
    kwargs_text = os.environ.get("SCE_LANGCHAIN_MODEL_KWARGS_JSON", "{}")
    kwargs = json.loads(kwargs_text)
    if not isinstance(kwargs, dict):
        raise ValueError("SCE_LANGCHAIN_MODEL_KWARGS_JSON must be an object")
    factory = getattr(importlib.import_module(module_name), attribute)
    return factory(**kwargs)


@pytest.mark.live_provider
def test_full_live_compile_smoke_is_separately_opted_in(record_property):
    if os.environ.get("SCE_RUN_LIVE_SMOKE") != "1":
        pytest.skip("set SCE_RUN_LIVE_SMOKE=1 to enable live-provider requests")
    if not os.environ.get("SCE_LANGCHAIN_MODEL_FACTORY"):
        pytest.fail(
            "live smoke needs SCE_LANGCHAIN_MODEL_FACTORY and consumer provider credentials"
        )

    connection = duckdb.connect(":memory:")
    connection.execute(
        "CREATE TABLE sales(day DATE, store_id INTEGER, revenue DOUBLE, orders INTEGER)"
    )
    connection.execute(
        "INSERT INTO sales VALUES "
        "('2026-03-01', 1, 100, 2), ('2026-03-01', 1, 60, 1), "
        "('2026-03-02', 2, 200, 5)"
    )
    connection.execute("CREATE TABLE stores(store_id INTEGER, region VARCHAR)")
    connection.execute("INSERT INTO stores VALUES (1, 'north'), (2, 'south')")
    objects = [
        {"key": "sales", "fqn": "main.sales", "hierarchy_columns": ["store_id"]},
        {"key": "stores", "fqn": "main.stores", "hierarchy_columns": ["region", "store_id"]},
    ]
    config = SemanticConfig(
        {
            "namespace": "live_smoke_metadata_only",
            "source": {"type": "duckdb"},
            "objects": objects,
            "storage": {"uri": "memory://"},
            "relations": {"query_budget_per_pair": 2, "max_pairs_per_run": 4},
            "enrichment": {
                "query_budget_per_object": 2,
                "hierarchy_query_budget_per_object": 2,
            },
        }
    )
    bridge = LangChainStructuredLLM(_configured_model())
    registry = Registry(MemoryStorage(), config.namespace)
    engine = SemanticEngine(
        config, registry=registry, source=DuckDBSource(connection, objects), llm=bridge
    )
    report = engine.sync(publish=True, enrich=True, relations=True)
    assert report["status"] == "published", report
    assert bridge.stage_calls.get("taxonomy", 0) >= 1
    assert bridge.stage_calls.get("families", 0) >= 1
    assert bridge.stage_calls.get("synthesis", 0) >= 1
    assert bridge.stage_calls.get("relations", 0) >= 1
    assert registry.load_semantic()["entities"].keys() == {"sales", "stores"}

    # Separate positive and negative deterministic checks use only synthetic
    # source data; model output never controls their verdicts.
    from semantic_context_engine.relations import validate_candidates

    source = engine.source
    snapshot = engine.load_active()
    valid, invalid = validate_candidates(
        source,
        snapshot.objects,
        [
            {
                "source": "sales",
                "target": "stores",
                "source_keys": ["store_id"],
                "target_keys": ["store_id"],
                "type": "join",
            },
            {
                "source": "sales",
                "target": "stores",
                "source_keys": ["not_a_column"],
                "target_keys": ["store_id"],
                "type": "join",
            },
        ],
        min_match_rate=0.5,
        query_budget_per_pair=1,
    )
    assert valid["verdict"] in {"accepted", "warning_one_to_many", "warning_many_to_many"}
    assert invalid["verdict"] == "not_checked"
    version = registry.load_active().version
    connection.close()
    runtime = RuntimeView(registry.storage, registry.namespace).as_tool()(["sales"])
    assert runtime["status"] == "fresh"
    assert runtime["catalog_version"] == version
    record_property("provider", bridge.provider_name)
    record_property("model", bridge.model_name)
    record_property("provider_calls", bridge.request_count)
    record_property("token_usage", json.dumps(bridge.usage_totals, sort_keys=True))
    record_property("latency_seconds", bridge.total_duration_seconds)
    record_property("schema_validation", "all required compiler stages completed")
    record_property("positive_validation", valid["verdict"])
    record_property("negative_validation", invalid["verdict"])
    record_property("semantic_result", "published synthetic catalog; no correctness claim")


def test_live_sampling_smoke_requires_its_own_opt_in(record_property):
    if os.environ.get("SCE_RUN_LIVE_SMOKE_SAMPLING") != "1":
        pytest.skip("sampling-enabled live requests require SCE_RUN_LIVE_SMOKE_SAMPLING=1")
    if not os.environ.get("SCE_LANGCHAIN_MODEL_FACTORY"):
        pytest.fail(
            "live smoke needs SCE_LANGCHAIN_MODEL_FACTORY and consumer provider credentials"
        )

    connection = duckdb.connect(":memory:")
    connection.execute(
        "CREATE TABLE sales(day DATE, store_id INTEGER, channel VARCHAR, revenue DOUBLE)"
    )
    connection.execute(
        "INSERT INTO sales VALUES ('2026-03-01', 1, 'web', 100), ('2026-03-01', 1, 'store', 60)"
    )
    objects = [{"key": "sales", "fqn": "main.sales"}]
    config = SemanticConfig(
        {
            "namespace": "live_smoke_approved_sampling",
            "source": {"type": "duckdb"},
            "objects": objects,
            "storage": {"uri": "memory://"},
            "enrichment": {
                "sampling": {
                    "enabled": True,
                    "mode": "rows",
                    "max_rows_per_object": 2,
                    "max_values_per_column": 2,
                    "max_payload_bytes": 1024,
                    "max_value_bytes": 64,
                    "max_queries_per_run": 1,
                    "allowed_columns": {"sales": ["channel", "revenue"]},
                }
            },
        }
    )
    bridge = LangChainStructuredLLM(_configured_model())
    registry = Registry(MemoryStorage(), config.namespace)
    engine = SemanticEngine(
        config, registry=registry, source=DuckDBSource(connection, objects), llm=bridge
    )
    report = engine.sync(publish=True, enrich=True, relations=False)
    assert report["status"] == "published", report
    sampling = report["enrichment"]["sampling"]["sales"]
    assert sampling["status"] == "complete", sampling
    assert 0 < sampling["query_count"] <= 1, sampling
    assert sampling["payload_bytes"] <= 1024, sampling
    record_property("provider", bridge.provider_name)
    record_property("model", bridge.model_name)
    record_property("provider_calls", bridge.request_count)
    record_property("token_usage", json.dumps(bridge.usage_totals, sort_keys=True))
    record_property("latency_seconds", bridge.total_duration_seconds)
    record_property("sampled_columns", "channel,revenue (synthetic rows only)")
    record_property("sample_query_count", sampling["query_count"])
    record_property("schema_validation", "semantic compile published")
    connection.close()
