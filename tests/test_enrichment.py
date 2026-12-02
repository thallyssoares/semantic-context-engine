"""Deterministic semantic pipeline tests using local synthetic DuckDB data."""

import duckdb

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.enrichment import DeterministicFakeLLM, FamilyColumnOutput
from semantic_context_engine.enrichment import enrich_object
from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import LocalStorage
from semantic_context_engine.sources.duckdb import DuckDBSource
from semantic_context_engine.runtime import RuntimeView


def _config(uri, objects, budget=2, hierarchy_budget=0):
    return SemanticConfig(
        {
            "namespace": "enrichment_test",
            "source": {"type": "duckdb"},
            "objects": objects,
            "storage": {"uri": str(uri)},
            "enrichment": {
                "query_budget_per_object": budget,
                "hierarchy_query_budget_per_object": hierarchy_budget,
            },
        }
    )


def test_three_stage_enrichment_grain_correction_and_readback(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE sales_data(day DATE, store_id INTEGER, channel VARCHAR, revenue DOUBLE)"
        )
        conn.execute(
            "INSERT INTO sales_data VALUES ('2026-01-01', 1, 'web', 10), ('2026-01-01', 1, 'store', 20)"
        )
        conn.execute("CREATE VIEW sales AS SELECT * FROM sales_data")
        objects = [{"key": "sales", "fqn": "main.sales", "description": "Sales by channel"}]
        llm = DeterministicFakeLLM(
            {
                "synthesis": {
                    "grain": ["day", "store_id"],
                    "time_column": "day",
                    "limitations": [],
                },
                "grain_correction": {"grain": ["day", "store_id", "channel"]},
            }
        )
        cfg = _config(tmp_path, objects)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=DuckDBSource(conn, objects), llm=llm)
        preview = engine.sync(enrich=True)
        assert preview["status"] == "dry_run", preview
        assert registry.load_active() is None, "enriched dry-run must remain read-only"
        entity_preview = preview["enrichment"]["grain_checks"]["sales"]
        assert entity_preview["status"] == "corrected", entity_preview
        assert entity_preview["rows"] == 2 and entity_preview["distinct_proposed"] == 1
        assert entity_preview["distinct_final"] == 2
        assert llm.calls == ["taxonomy", "families", "synthesis", "grain_correction"]

        published = engine.sync(publish=True, enrich=True)
        assert published["status"] == "published", published
        semantic = registry.load_semantic()
        entity = semantic["entities"]["sales"]
        assert entity["status"] == "proposed"
        assert entity["grain"] == ["day", "store_id", "channel"]
        assert entity["grain_check"]["status"] == "corrected"
        assert entity["time_column"] == "day"
        assert len(entity["columns"]) == 4
        assert entity["provenance"]["model"] == "deterministic-fake"
        assert entity["provenance"]["provider"] == "fake"
        assert entity["provenance"]["schema_version"] == "semantic-output-v1"
        assert entity["provenance"]["compiler_version"] == "sce-compiler-v1"
        assert entity["provenance"]["status"] == "proposed"
        completed_calls = list(llm.calls)
        again = engine.sync(publish=True, enrich=True)
        assert again["status"] == "no_changes", again
        assert llm.calls == completed_calls, "unchanged objects must not call the LLM"
    finally:
        conn.close()


def test_explicit_recompile_reenriches_unchanged_objects_only_when_requested(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE orders(order_id INTEGER, amount DOUBLE)")
        objects = [{"key": "orders", "fqn": "main.orders"}]
        llm = DeterministicFakeLLM()
        cfg = _config(tmp_path, objects, budget=0)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=DuckDBSource(conn, objects), llm=llm)

        first = engine.sync(publish=True, enrich=True)
        calls_after_first = list(llm.calls)
        ordinary = engine.sync(publish=True, enrich=True)
        assert ordinary["status"] == "no_changes"
        assert llm.calls == calls_after_first

        recompiled = engine.sync(publish=True, recompile=True)
        assert recompiled["status"] == "published", recompiled
        assert recompiled["enrichment"]["recompiled"] is True
        assert recompiled["enrichment"]["enriched"] == ["orders"]
        assert llm.calls[len(calls_after_first) :] == ["taxonomy", "families", "synthesis"]
        assert registry.load_active().version != first["candidate"]
    finally:
        conn.close()


def test_explicit_recompile_invalidates_changed_hierarchy_evidence_and_runtime_chain(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE store_dim(region VARCHAR, city VARCHAR, store_id INTEGER)")
        conn.execute(
            "INSERT INTO store_dim VALUES "
            "('north','A',1),('north','A',2),('north','C',3),('south','B',4)"
        )
        objects = [
            {
                "key": "store_dim",
                "fqn": "main.store_dim",
                "hierarchy_columns": ["region", "city", "store_id"],
            }
        ]
        columns = [
            {
                "name": name,
                "family": "location",
                "role": "id" if name == "store_id" else "dimension",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic approved fixture",
            }
            for name in ("region", "city", "store_id")
        ]
        llm = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": ["store_id"], "time_column": None, "limitations": []},
            }
        )
        cfg = _config(tmp_path, objects, budget=0, hierarchy_budget=6)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=DuckDBSource(conn, objects), llm=llm)
        first = engine.sync(publish=True, enrich=True)
        assert first["status"] == "published", first
        initial_entity = registry.load_semantic()["entities"]["store_dim"]
        assert ["region", "city", "store_id"] in initial_entity["hierarchies"]
        tool = RuntimeView(LocalStorage(str(tmp_path)), cfg.namespace).as_tool()
        first_detail = tool(["store_dim"])["data"]["objetos"][0]
        assert ["region", "city", "store_id"] in first_detail["hierarquias"]
        assert (
            next(
                item
                for item in first_detail["hierarchy_details"]
                if item["path"] == ["region", "city", "store_id"]
            )["status"]
            == "verified"
        )

        # Source data changed without a DDL/fingerprint change. Ordinary sync
        # intentionally does not pay to refresh semantic evidence.
        conn.execute("INSERT INTO store_dim VALUES ('south','A',5)")
        ordinary = engine.sync(publish=True, enrich=True)
        assert ordinary["status"] == "no_changes", ordinary
        assert registry.load_active().version == first["candidate"]

        refreshed = engine.sync(publish=True, recompile=True)
        assert refreshed["status"] == "published", refreshed
        updated_entity = registry.load_semantic()["entities"]["store_dim"]
        assert ["region", "city", "store_id"] not in updated_entity["hierarchies"]
        invalid_edge = next(
            item
            for item in updated_entity["hierarchy_evidence"]
            if item["parent"] == "region" and item["child"] == "city"
        )
        assert invalid_edge["status"] == "failed"

        updated_detail = tool(["store_dim"])["data"]["objetos"][0]
        assert ["region", "city", "store_id"] not in updated_detail["hierarquias"]
        assert not any(
            item["path"] == ["region", "city", "store_id"]
            for item in updated_detail["hierarchy_details"]
        )
        assert any(
            item["parent"] == "region" and item["child"] == "city" and item["status"] == "failed"
            for item in updated_detail["hierarchy_evidence"]
        )
    finally:
        conn.close()


def test_grain_query_counts_null_groups_and_budget_marks_unverified(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(day DATE, channel VARCHAR)")
        conn.execute(
            "INSERT INTO sales VALUES ('2026-01-01', NULL), ('2026-01-01', NULL), ('2026-01-01', 'web')"
        )
        objects = [{"key": "sales", "fqn": "main.sales"}]
        source = DuckDBSource(conn, objects)
        structural = __import__(
            "semantic_context_engine.normalization",
            fromlist=["normalize_object_metadata"],
        ).normalize_object_metadata(source.describe("sales"))
        rows, distinct = source.count_rows_and_distinct(structural, ["day", "channel"])
        assert (rows, distinct) == (3, 2), (rows, distinct)

        llm = DeterministicFakeLLM(
            {
                "synthesis": {
                    "grain": ["day"],
                    "time_column": "day",
                    "limitations": [],
                },
                "grain_correction": {"grain": ["day", "channel"]},
            }
        )
        cfg = _config(tmp_path, objects, budget=1)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source, llm=llm)
        calls = []
        original_count = source.count_rows_and_distinct
        source.count_rows_and_distinct = lambda structural, columns: (
            calls.append(tuple(columns)) or original_count(structural, columns)
        )
        report = engine.sync(enrich=True)
        check = report["enrichment"]["grain_checks"]["sales"]
        assert check["status"] == "unverified", check
        assert "budget exhausted" in check["reason"].lower(), check
        assert calls == [("day",)], calls
        assert llm.calls == ["taxonomy", "families", "synthesis", "grain_correction"]
        assert not registry.load_active()
    finally:
        conn.close()


def test_provenance_redacts_untrusted_provider_identity():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(sales_id INTEGER, amount DOUBLE)")
        source = DuckDBSource(conn, [{"key": "sales", "fqn": "main.sales"}])
        structural = normalize_object_metadata(source.describe("sales"))
        llm = DeterministicFakeLLM()
        llm.provider_name = "credential=private"
        llm.model_name = "credential=private"
        llm.prompt_version = "credential=private"
        entity = enrich_object(source, structural, llm)
        assert entity.provenance["provider"] == "redacted"
        assert entity.provenance["model"] == "redacted"
        assert entity.provenance["prompt_version"] == "redacted"
        assert "credential=private" not in repr(entity.provenance)
    finally:
        conn.close()


def test_family_output_keeps_recompute_candidates_optional_for_legacy_structured_llm():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(sales_id INTEGER, amount DOUBLE)")
        source = DuckDBSource(conn, [{"key": "sales", "fqn": "main.sales"}])
        structural = normalize_object_metadata(source.describe("sales"))

        class LegacyOutputLLM(DeterministicFakeLLM):
            def generate(self, stage, context, schema, *, timeout_seconds=30):
                result = dict(
                    super().generate(stage, context, schema, timeout_seconds=timeout_seconds)
                )
                if stage == "families":
                    for column in result["columns"]:
                        column.pop("recompute_candidates", None)
                return result

        entity = enrich_object(source, structural, LegacyOutputLLM())
        assert all(column["recompute_candidates"] == [] for column in entity.columns)
    finally:
        conn.close()


def test_family_role_schema_enumerates_supported_roles():
    schema = FamilyColumnOutput.model_json_schema()
    role_schema = schema["properties"]["role"]
    assert role_schema["type"] == "string"
    assert role_schema["enum"] == [
        "dimension",
        "id",
        "date",
        "additive_measure",
        "non_additive_measure",
        "flag",
        "text",
        "technical",
    ]
    assert "role" in schema["required"]


def test_invalid_column_reference_blocks_enriched_publish(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(revenue DOUBLE)")
        objects = [{"key": "sales", "fqn": "main.sales"}]
        llm = DeterministicFakeLLM(
            {
                "families": {
                    "columns": [
                        {
                            "name": "imagined",
                            "family": "sales",
                            "role": "dimension",
                            "description": "",
                            "recompute_from": [],
                            "evidence": "test",
                        }
                    ]
                },
            }
        )
        cfg = _config(tmp_path, objects)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=DuckDBSource(conn, objects), llm=llm)
        report = engine.sync(publish=True, enrich=True)
        assert report["status"] == "failed", report
        assert report["enrichment_failed"]["sales"] == "validation_failed", report
        assert registry.load_active() is None
    finally:
        conn.close()


def test_one_grain_correction_that_still_duplicates_is_marked_failed(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales_data(day DATE, store_id INTEGER, channel VARCHAR)")
        conn.execute(
            "INSERT INTO sales_data VALUES ('2026-01-01', 1, 'web'), ('2026-01-01', 1, 'web')"
        )
        conn.execute("CREATE VIEW sales AS SELECT * FROM sales_data")
        objects = [{"key": "sales", "fqn": "main.sales"}]
        llm = DeterministicFakeLLM(
            {
                "synthesis": {
                    "grain": ["day"],
                    "time_column": "day",
                    "limitations": [],
                },
                "grain_correction": {"grain": ["day", "store_id"]},
            }
        )
        cfg = _config(tmp_path, objects)
        engine = SemanticEngine(
            cfg,
            registry=Registry(LocalStorage(str(tmp_path)), cfg.namespace),
            source=DuckDBSource(conn, objects),
            llm=llm,
        )
        source = engine.source
        calls = []
        original_count = source.count_rows_and_distinct
        source.count_rows_and_distinct = lambda structural, columns: (
            calls.append(tuple(columns)) or original_count(structural, columns)
        )
        report = engine.sync(publish=True, enrich=True)
        check = report["enrichment"]["grain_checks"]["sales"]
        assert check["status"] == "failed" and check["distinct_final"] == 1, check
        assert llm.calls.count("grain_correction") == 1, llm.calls
        assert calls == [("day",), ("day", "store_id")], calls
        entity = engine.load_semantic()["entities"]["sales"]
        assert any("Grain is failed" in msg for msg in entity["limitations"]), entity
    finally:
        conn.close()


def test_semantic_artifact_write_failure_keeps_previous_active(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(day DATE, store_id INTEGER)")
        conn.execute("INSERT INTO sales VALUES ('2026-01-01', 1)")
        objects = [{"key": "sales", "fqn": "main.sales"}]
        cfg = _config(tmp_path, objects)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        source = DuckDBSource(conn, objects)
        engine = SemanticEngine(cfg, registry=registry, source=source, llm=DeterministicFakeLLM())
        first = engine.sync(publish=True)
        assert first["status"] == "published", first
        before = registry.load_active()
        prior_semantic = registry.load_semantic(before.version)

        def fail_semantic_write(filename, data):
            if filename.endswith("/semantic.json"):
                raise OSError("injected semantic artifact write failure")
            return original_write(filename, data)

        original_write = registry.storage.write_json_exclusive
        registry.storage.write_json_exclusive = fail_semantic_write
        failed = engine.sync(publish=True, enrich=True)
        assert failed["status"] == "failed", failed
        assert failed["failed"]["publish"] == "storage_unavailable"
        after = registry.load_active()
        assert after.version == before.version
        assert registry.load_semantic(before.version) == prior_semantic
    finally:
        conn.close()


def test_source_without_aggregate_capability_reports_unverified_grain(tmp_path):
    from semantic_context_engine.sources.fake import FakeSource

    objects = [{"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"}]
    cfg = SemanticConfig(
        {
            "namespace": "enrichment_test",
            "source": {"type": "fake"},
            "objects": objects,
            "storage": {"uri": str(tmp_path)},
        }
    )
    llm = DeterministicFakeLLM()
    engine = SemanticEngine(
        cfg,
        registry=Registry(LocalStorage(str(tmp_path)), cfg.namespace),
        source=FakeSource(),
        llm=llm,
    )
    report = engine.sync(publish=True, enrich=True)
    entity = report["enrichment"]["grain_checks"]["vendas_diarias"]
    assert entity["status"] == "unverified", entity
    assert "no aggregate grain verification capability" in entity["reason"], entity
    persisted = engine._registry.load_semantic(report["candidate"])
    assert any(
        "Grain is unverified" in item
        for item in persisted["entities"]["vendas_diarias"]["limitations"]
    )


def test_existing_structural_snapshot_can_be_enriched_semantic_only(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE source_data(day DATE, store_id INTEGER)")
        conn.execute("INSERT INTO source_data VALUES ('2026-01-01', 1)")
        conn.execute("CREATE VIEW sales AS SELECT * FROM source_data")
        objects = [{"key": "sales", "fqn": "main.sales"}]
        cfg = _config(tmp_path, objects)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(
            cfg,
            registry=registry,
            source=DuckDBSource(conn, objects),
            llm=DeterministicFakeLLM(),
        )
        structural = engine.sync(publish=True)
        assert structural["status"] == "published", structural
        before = registry.load_active()
        semantic_only = engine.sync(publish=True, enrich=True)
        assert semantic_only["status"] == "published", semantic_only
        after = registry.load_active()
        assert after.version != before.version
        assert after.objects["sales"].discovered_at == before.objects["sales"].discovered_at
        assert registry.load_semantic()["entities"]["sales"]["grain_check"]["status"] == "verified"
    finally:
        conn.close()
