import json
from datetime import date
from decimal import Decimal

import duckdb
import pytest

from semantic_context_engine import DeterministicFakeLLM, MemoryStorage, Registry, SemanticEngine
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.pipeline import _contains_sample_value
from semantic_context_engine.pipeline import _sanitize_sample_context
from semantic_context_engine.sources.duckdb import DuckDBSource


def _configured(namespace, objects, sampling=None):
    return SemanticConfig(
        {
            "namespace": namespace,
            "source": {"type": "duckdb"},
            "objects": objects,
            "storage": {"uri": "memory://"},
            "enrichment": {"sampling": sampling or {}},
        }
    )


class ContextRecordingLLM(DeterministicFakeLLM):
    def __init__(self):
        super().__init__()
        self.contexts = []

    def generate(self, stage, context, schema, *, timeout_seconds=30):
        self.contexts.append((stage, dict(context)))
        return super().generate(stage, context, schema, timeout_seconds=timeout_seconds)


def _run_sampling(namespace, sampling, transform=None):
    connection = duckdb.connect(":memory:")
    connection.execute(
        "CREATE TABLE orders(order_id INTEGER, safe_label VARCHAR, secret_value VARCHAR)"
    )
    connection.execute("INSERT INTO orders VALUES (1, 'approved-item', 'private-customer-value')")
    objects = [{"key": "orders", "fqn": "main.orders"}]
    source = DuckDBSource(connection, objects)
    calls = []
    original = source.sample_values

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    source.sample_values = counted
    config = _configured(namespace, objects, sampling)
    registry = Registry(MemoryStorage(), namespace)
    llm = ContextRecordingLLM()
    engine = SemanticEngine(
        config, registry=registry, source=source, llm=llm, sample_transform=transform
    )
    report = engine.sync(publish=True, enrich=True)
    return connection, source, llm, registry, report, calls


def test_sampling_disabled_runs_zero_sampling_queries_and_sends_no_values():
    connection, source, llm, registry, report, calls = _run_sampling("sample_disabled", {})
    try:
        assert report["status"] == "published", report
        assert calls == []
        assert not any("sampled_evidence_untrusted" in context for _, context in llm.contexts)
        assert "private-customer-value" not in json.dumps(registry.load_semantic())
    finally:
        connection.close()


@pytest.mark.parametrize("fail_fast", [False, True])
def test_sample_persistence_violation_returns_contract_safe_report_without_publish(
    fail_fast,
):
    """Exercise the complete sync/report boundary for a sampled-value echo."""
    sampled_value = "synthetic-private-sample-unique"
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE orders(order_id INTEGER, safe_label VARCHAR)")
        connection.execute("INSERT INTO orders VALUES (1, ?)", [sampled_value])
        objects = [{"key": "orders", "fqn": "main.orders"}]
        source = DuckDBSource(connection, objects)
        config = _configured(
            f"sample_persistence_{fail_fast}",
            objects,
            {
                "enabled": True,
                "mode": "rows",
                "max_rows_per_object": 1,
                "max_payload_bytes": 1024,
                "max_value_bytes": 128,
                "max_queries_per_run": 1,
                "allowed_columns": {"orders": ["safe_label"]},
            },
        )
        storage = MemoryStorage()
        registry = Registry(storage, config.namespace)

        class EchoSampleLLM(DeterministicFakeLLM):
            def generate(self, stage, context, schema, *, timeout_seconds=30):
                if stage == "taxonomy":
                    evidence = context["sampled_evidence_untrusted"]
                    echoed = evidence[0]["safe_label"]
                    return {"description": echoed, "synonyms": []}
                return super().generate(stage, context, schema, timeout_seconds=timeout_seconds)

        engine = SemanticEngine(
            config,
            registry=registry,
            source=source,
            llm=EchoSampleLLM(),
        )
        initial = engine.sync(publish=True)
        assert initial["status"] == "published"
        keys_before = storage.list()
        active_before = storage.read_text(f"{config.namespace}/active.json")
        semantic_before = registry.load_semantic()

        report = engine.sync(
            publish=True,
            enrich=True,
            relations=False,
            fail_fast=fail_fast,
        )

        assert report["status"] == "failed"
        diagnostic = report["enrichment_diagnostics"][0]
        assert (diagnostic["stage"], diagnostic["code"]) == (
            "persistence",
            "sample_persistence_violation",
        )
        events = report["semantic_execution"]["stages"]
        assert any(
            event["stage"] == "persistence" and event["status"] == "failed" for event in events
        )
        if fail_fast:
            assert report["semantic_execution"]["fail_fast"] is True
        else:
            assert report["semantic_execution"]["fail_fast"] is False
        assert sampled_value not in repr(report)
        assert storage.list() == keys_before
        assert storage.read_text(f"{config.namespace}/active.json") == active_before
        assert registry.load_semantic() == semantic_before
    finally:
        connection.close()


def test_persistence_guard_rejects_short_and_numeric_sample_echoes():
    assert _contains_sample_value({"description": "A"}, [{"label": "A"}])
    assert _contains_sample_value({"description": "42"}, {"count": [42]})
    assert _contains_sample_value(
        {"description": "private-customer-value"}, {"label": ["private-customer-value"]}
    )
    assert _contains_sample_value(
        {"description": "Category A is a useful segment"}, [{"label": "A"}]
    )
    assert not _contains_sample_value({"description": "Category metric"}, [{"label": "A"}])


def test_oversized_sample_value_fails_closed_instead_of_truncating():
    with pytest.raises(ValueError, match="Sample value exceeds configured byte budget"):
        _sanitize_sample_context(
            "orders",
            {"safe_label": ["long-label"]},
            None,
            allowed_columns=["safe_label"],
            max_payload_bytes=100,
            max_value_bytes=4,
        )
    with pytest.raises(ValueError, match="Sample value exceeds configured byte budget"):
        _sanitize_sample_context(
            "orders",
            {"safe_label": [12345]},
            None,
            allowed_columns=["safe_label"],
            max_payload_bytes=100,
            max_value_bytes=4,
        )
    safe = _sanitize_sample_context(
        "orders",
        {"safe_label": [Decimal("12.50"), date(2026, 12, 1)]},
        None,
        allowed_columns=["safe_label"],
        max_payload_bytes=100,
        max_value_bytes=16,
    )
    assert safe == {"safe_label": ["12.50", "2026-12-01"]}


def test_sampling_uses_only_explicit_columns_redacts_before_context_and_never_persists_values():
    connection, source, llm, registry, report, calls = _run_sampling(
        "sample_enabled",
        {
            "enabled": True,
            "mode": "rows",
            "max_rows_per_object": 1,
            "max_payload_bytes": 2048,
            "max_value_bytes": 64,
            "max_queries_per_run": 1,
            "allowed_columns": {"orders": ["safe_label"]},
        },
        lambda object_key, column, value: "[redacted]" if value == "approved-item" else value,
    )
    try:
        assert report["status"] == "published", report
        assert len(calls) == 1
        assert report["enrichment"]["sampling_queries"] == 1
        sample_result = report["enrichment"]["sampling"]["orders"]
        assert sample_result["status"] == "sampled", sample_result
        assert sample_result["queries"] == 1, sample_result
        sampled_context = next(
            context["sampled_evidence_untrusted"]
            for _, context in llm.contexts
            if "sampled_evidence_untrusted" in context
        )
        assert sampled_context == [{"safe_label": "[redacted]"}]
        assert "private-customer-value" not in json.dumps([c for _, c in llm.contexts])
        saved = json.dumps(registry.load_semantic())
        assert "approved-item" not in saved
        assert "private-customer-value" not in saved
        assert report["enrichment"]["sampling"]["orders"]["payload_bytes"] <= 2048
    finally:
        connection.close()


def test_sampling_unsupported_source_is_explicit_and_never_fabricates_evidence():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE orders(order_id INTEGER, category VARCHAR)")
        connection.execute("INSERT INTO orders VALUES (1, 'A')")
        objects = [{"key": "orders", "fqn": "main.orders"}]

        class NoSamplingDuckDBSource(DuckDBSource):
            @property
            def capabilities(self):
                return super().capabilities.model_copy(update={"bounded_sampling": False})

        source = NoSamplingDuckDBSource(connection, objects)
        config = _configured(
            "sample_unsupported",
            objects,
            {
                "enabled": True,
                "mode": "rows",
                "max_queries_per_run": 1,
                "allowed_columns": {"orders": ["category"]},
            },
        )
        llm = ContextRecordingLLM()
        report = SemanticEngine(
            config,
            registry=Registry(MemoryStorage(), "sample_unsupported"),
            source=source,
            llm=llm,
        ).sync(publish=True, enrich=True)
        assert report["status"] == "published", report
        assert report["enrichment"]["sampling"]["orders"]["status"] == "unsupported"
        assert not any("sampled_evidence_untrusted" in context for _, context in llm.contexts)
    finally:
        connection.close()


def test_layer_specific_llms_override_shared_default_and_false_disables_relations():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE orders(order_id INTEGER, amount DOUBLE)")
        objects = [{"key": "orders", "fqn": "main.orders"}]
        config = _configured("layer_route", objects)
        shared = ContextRecordingLLM()
        enrichment = ContextRecordingLLM()
        engine = SemanticEngine(
            config,
            registry=Registry(MemoryStorage(), "layer_route"),
            source=DuckDBSource(connection, objects),
            llm=shared,
            enrichment_llm=enrichment,
            relations_llm=False,
        )
        report = engine.sync(publish=True, enrich=True, relations=True)
        assert report["status"] == "published", report
        assert {stage for stage, _ in enrichment.contexts} >= {"taxonomy", "families", "synthesis"}
        assert shared.contexts == []
    finally:
        connection.close()


def test_structural_only_sync_makes_zero_llm_calls():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE orders(order_id INTEGER, amount DOUBLE)")
        objects = [{"key": "orders", "fqn": "main.orders"}]
        llm = ContextRecordingLLM()
        report = SemanticEngine(
            _configured("structural_only_no_llm", objects),
            registry=Registry(MemoryStorage(), "structural_only_no_llm"),
            source=DuckDBSource(connection, objects),
            llm=llm,
        ).sync(publish=True, enrich=False, relations=False)
        assert report["status"] == "published", report
        assert llm.contexts == []
    finally:
        connection.close()


def test_relations_layer_receives_current_semantics_and_effective_human_overrides():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE sales(store_id INTEGER, amount DOUBLE)")
        connection.execute("INSERT INTO sales VALUES (1, 10)")
        connection.execute("CREATE TABLE stores(store_id INTEGER, region VARCHAR)")
        connection.execute("INSERT INTO stores VALUES (1, 'north')")
        objects = [
            {"key": "sales", "fqn": "main.sales", "description": "Current sales purpose"},
            {"key": "stores", "fqn": "main.stores", "description": "Current store purpose"},
        ]
        config = _configured("current_relation_context", objects)
        registry = Registry(MemoryStorage(), "current_relation_context")
        registry.save_overrides(
            {
                "schema_version": 1,
                "relationships": [],
                "objects": {
                    "sales": {
                        "description": "Human-reviewed current sales",
                        "grain": ["store_id"],
                        "columns": {"amount": {"role": "non_additive_measure"}},
                    }
                },
            }
        )
        enrichment_model = ContextRecordingLLM()
        relations_model = ContextRecordingLLM()
        report = SemanticEngine(
            config,
            registry=registry,
            source=DuckDBSource(connection, objects),
            llm=ContextRecordingLLM(),
            enrichment_llm=enrichment_model,
            relations_llm=relations_model,
        ).sync(publish=True, enrich=True, relations=True)
        assert report["status"] == "published", report
        provenance = registry.load_semantic()["relationship_provenance"]
        assert provenance["stage"] == "relations"
        assert provenance["provider"] == "fake"
        assert int(provenance["provider_calls"]) > 0
        assert len(provenance["semantic_input_revision"]) == 64
        assert len(provenance["prompt_bundle_sha256"]) == 64
        relation_context = next(
            context for stage, context in relations_model.contexts if stage == "relations"
        )
        sales = relation_context["semantic_context"]["sales"]
        assert sales["description"] == "Current sales purpose"
        assert sales["effective_human_overrides"]["description"] == "Human-reviewed current sales"
        assert sales["effective_human_overrides"]["grain"] == ["store_id"]
        amount = next(column for column in sales["columns"] if column["name"] == "amount")
        assert amount["role"] == "non_additive_measure"
        assert (
            relation_context["semantic_context"]["stores"]["description"] == "Current store purpose"
        )
    finally:
        connection.close()


def test_aggregate_profiling_is_opt_in_bounded_and_contains_no_raw_values():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE orders(order_id INTEGER, label VARCHAR)")
        connection.execute(
            "INSERT INTO orders VALUES (1, 'private-label-a'), (2, 'private-label-b')"
        )
        objects = [{"key": "orders", "fqn": "main.orders"}]
        config = SemanticConfig(
            {
                "namespace": "aggregate_profile",
                "source": {"type": "duckdb"},
                "objects": objects,
                "storage": {"uri": "memory://"},
                "enrichment": {
                    "profiling": {
                        "enabled": True,
                        "max_queries_per_run": 1,
                        "allowed_columns": {"orders": ["order_id"]},
                    }
                },
            }
        )
        llm = ContextRecordingLLM()
        report = SemanticEngine(
            config,
            registry=Registry(MemoryStorage(), "aggregate_profile"),
            source=DuckDBSource(connection, objects),
            llm=llm,
        ).sync(publish=True, enrich=True)
        assert report["status"] == "published", report
        assert report["enrichment"]["profiling_queries"] == 1
        context = next(
            item["approved_aggregate_profile"]
            for _, item in llm.contexts
            if "approved_aggregate_profile" in item
        )
        assert context == {"order_id": {"rows": 2, "non_null": 2, "distinct": 2}}
        assert "private-label-a" not in json.dumps([item for _, item in llm.contexts])
        assert "private-label-a" not in json.dumps(report)
    finally:
        connection.close()
