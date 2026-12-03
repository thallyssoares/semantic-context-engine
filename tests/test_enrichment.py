"""Deterministic semantic pipeline tests using local synthetic DuckDB data."""

import copy
import duckdb
import pytest
from pydantic import ValidationError as PydanticValidationError

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.enrichment import DeterministicFakeLLM, FamilyColumnOutput
from semantic_context_engine.enrichment import enrich_object
from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import LocalStorage
from semantic_context_engine.sources.duckdb import DuckDBSource
from semantic_context_engine.runtime import RuntimeView
from semantic_context_engine.errors import SemanticValidationError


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


def test_temporal_type_role_conflicts_are_reported_and_human_override_wins(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE temporal_events(event_time TIMESTAMP, label VARCHAR, amount DOUBLE)"
        )
        conn.execute("INSERT INTO temporal_events VALUES ('2026-01-01 10:00:00', 'morning', 1)")
        objects = [{"key": "events", "fqn": "main.temporal_events"}]
        columns = [
            {
                "name": "event_time",
                "family": "time",
                "role": "dimension",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic model proposal",
            },
            {
                "name": "label",
                "family": "time",
                "role": "date",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic model proposal",
            },
            {
                "name": "amount",
                "family": "metric",
                "role": "additive_measure",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic model proposal",
            },
        ]
        llm = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {
                    "grain": ["event_time"],
                    "time_column": "amount",
                    "limitations": [],
                },
            }
        )
        cfg = _config(tmp_path, objects, budget=0)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=DuckDBSource(conn, objects), llm=llm)
        report = engine.sync(publish=True, enrich=True)
        assert report["status"] == "published", report
        entity = registry.load_semantic()["entities"]["events"]
        conflicts = entity["temporal_conflicts"]
        assert {item["kind"] for item in conflicts} == {
            "structural_type_role_conflict",
            "time_column_role_conflict",
            "time_column_type_conflict",
        }
        runtime = RuntimeView(registry.storage, cfg.namespace).as_tool()(["events"])
        detail = runtime["data"]["objetos"][0]
        assert len(detail["temporal_conflicts"]) == 4

        # Simulate a previously persisted artifact written before the new
        # conflict field existed; runtime must derive the same review signal.
        persisted_entity = registry.load_semantic()
        legacy_entity = copy.deepcopy(persisted_entity)
        legacy_entity["entities"]["events"].pop("temporal_conflicts")
        for column in legacy_entity["entities"]["events"]["columns"]:
            column.pop("formula_proposals", None)
        active = registry.load_active()
        registry.storage.write_json(
            f"{cfg.namespace}/snapshots/{active.version}/semantic.json", legacy_entity
        )
        legacy_detail = RuntimeView(registry.storage, cfg.namespace).as_tool()(["events"])["data"][
            "objetos"
        ][0]
        assert len(legacy_detail["temporal_conflicts"]) == 4
        registry.storage.write_json(
            f"{cfg.namespace}/snapshots/{active.version}/semantic.json", persisted_entity
        )

        registry.save_overrides(
            {
                "schema_version": 1,
                "objects": {
                    "events": {
                        "time_column": "event_time",
                        "columns": {"event_time": {"role": "date"}},
                    }
                },
                "relationships": [],
            }
        )
        overridden = RuntimeView(registry.storage, cfg.namespace).as_tool()(["events"])
        overridden_detail = overridden["data"]["objetos"][0]
        assert overridden_detail["coluna_tempo"] == "event_time"
        event_time = next(
            item for item in overridden_detail["colunas"] if item["coluna"] == "event_time"
        )
        assert event_time["papel"] == "date"
        assert any(
            item.get("column") == "event_time" and item.get("human_override_applied") == "true"
            for item in overridden_detail["temporal_conflicts"]
        )
    finally:
        conn.close()


def test_formula_proposal_keeps_operator_unknown_for_two_ordered_operands(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE formulas(day DATE, numerator DOUBLE, denominator DOUBLE, rate DOUBLE)"
        )
        conn.execute("INSERT INTO formulas VALUES ('2026-01-01', 10, 2, 5)")
        objects = [{"key": "formulas", "fqn": "main.formulas"}]
        columns = [
            {
                "name": "day",
                "family": "time",
                "role": "date",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic",
            },
            {
                "name": "numerator",
                "family": "metric",
                "role": "additive_measure",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic",
            },
            {
                "name": "denominator",
                "family": "metric",
                "role": "additive_measure",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic",
            },
            {
                "name": "rate",
                "family": "metric",
                "role": "non_additive_measure",
                "description": "",
                "recompute_from": ["denominator", "numerator"],
                "evidence": "operand-only proposal",
            },
        ]
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": ["day"], "time_column": "day", "limitations": []},
            }
        )
        cfg = _config(tmp_path, objects, budget=0)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(
            cfg, registry=registry, source=DuckDBSource(conn, objects), llm=fake
        )
        report = engine.sync(publish=True, enrich=True)
        assert report["status"] == "published", report
        stored = registry.load_semantic()["entities"]["formulas"]
        rate = next(item for item in stored["columns"] if item["name"] == "rate")
        assert rate["formula_proposals"] == [
            {
                "operator": "unknown",
                "operands": ["denominator", "numerator"],
                "proposal_status": "proposed",
                "schema_status": "valid",
                "coverage_status": "unverified",
                "numerical_evidence_status": "not_measured",
                "approval_status": "not_approved",
            }
        ]
        runtime = RuntimeView(registry.storage, cfg.namespace).as_tool()(["formulas"])
        rate_runtime = next(
            item for item in runtime["data"]["objetos"][0]["colunas"] if item["coluna"] == "rate"
        )
        assert rate_runtime["formula_proposals"][0]["operator"] == "unknown"
        assert rate_runtime["formula_proposals"][0]["operands"] == [
            "denominator",
            "numerator",
        ]
    finally:
        conn.close()


def test_formula_operator_is_explicit_and_never_uses_untrusted_expression(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE formula_explicit(num DOUBLE, den DOUBLE, rate DOUBLE)")
        conn.execute("INSERT INTO formula_explicit VALUES (10, 2, 5)")
        objects = [{"key": "formula_explicit", "fqn": "main.formula_explicit"}]
        columns = [
            {
                "name": "num",
                "family": "metric",
                "role": "additive_measure",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic",
            },
            {
                "name": "den",
                "family": "metric",
                "role": "additive_measure",
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic",
            },
            {
                "name": "rate",
                "family": "metric",
                "role": "non_additive_measure",
                "description": "",
                "recompute_from": [],
                "formula_operator": "ratio_of_sums",
                "formula_operands": ["den", "num"],
                "evidence": "synthetic explicit proposal",
            },
        ]
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {
                    "grain": ["num"],
                    "time_column": None,
                    "limitations": [],
                },
            }
        )
        structural = normalize_object_metadata(
            DuckDBSource(conn, objects).describe("formula_explicit")
        )
        entity = enrich_object(DuckDBSource(conn, objects), structural, fake, query_budget=0)
        rate = next(item for item in entity.to_dict()["columns"] if item["name"] == "rate")
        assert rate["formula_proposals"][0]["operator"] == "ratio_of_sums"
        assert rate["formula_proposals"][0]["operands"] == ["den", "num"]
        assert rate["formula_proposals"][0]["approval_status"] == "not_approved"
        assert "formula" not in rate, "proposal metadata is not executable SQL"
    finally:
        conn.close()


def test_operator_binds_to_primary_recompute_refs_not_candidate_alternatives(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE formula_binding(num DOUBLE, den DOUBLE, rate DOUBLE)")
        objects = [{"key": "formula_binding", "fqn": "main.formula_binding"}]
        columns = [
            {
                "name": name,
                "family": "metrics",
                "role": role,
                "description": "",
                "recompute_from": (["num", "den"] if name == "rate" else []),
                "evidence": "synthetic",
            }
            for name, role in (
                ("num", "additive_measure"),
                ("den", "additive_measure"),
                ("rate", "non_additive_measure"),
            )
        ]
        rate = next(item for item in columns if item["name"] == "rate")
        rate["formula_operator"] = "ratio_of_sums"
        # This is intentionally a different candidate; it must not inherit
        # the operator attached to the primary ordered operands.
        rate["recompute_candidates"] = [["den", "num"]]
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": ["num"], "time_column": None, "limitations": []},
            }
        )
        source = DuckDBSource(conn, objects)
        structural = normalize_object_metadata(source.describe("formula_binding"))
        entity = enrich_object(source, structural, fake, query_budget=0)
        proposal = next(item for item in entity.to_dict()["columns"] if item["name"] == "rate")[
            "formula_proposals"
        ]
        assert [item["operands"] for item in proposal] == [["num", "den"], ["den", "num"]]
        assert [item["operator"] for item in proposal] == ["ratio_of_sums", "unknown"]
    finally:
        conn.close()


def test_explicit_operator_uses_legacy_primary_refs_when_formula_operands_omitted(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE formula_fallback(num DOUBLE, den DOUBLE, rate DOUBLE)")
        objects = [{"key": "formula_fallback", "fqn": "main.formula_fallback"}]
        columns = [
            {
                "name": name,
                "family": "metrics",
                "role": role,
                "description": "",
                "recompute_from": ["num", "den"] if name == "rate" else [],
                "formula_operator": "ratio_of_sums" if name == "rate" else None,
                "evidence": "synthetic",
            }
            for name, role in (
                ("num", "additive_measure"),
                ("den", "additive_measure"),
                ("rate", "non_additive_measure"),
            )
        ]
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": ["num"], "time_column": None, "limitations": []},
            }
        )
        source = DuckDBSource(conn, objects)
        structural = normalize_object_metadata(source.describe("formula_fallback"))
        entity = enrich_object(source, structural, fake, query_budget=0)
        rate = next(item for item in entity.to_dict()["columns"] if item["name"] == "rate")
        assert rate["formula_proposals"][0]["operator"] == "ratio_of_sums"
        assert rate["formula_proposals"][0]["operands"] == ["num", "den"]
    finally:
        conn.close()


def test_explicit_formula_operands_are_included_in_slice_coverage_budget():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE profiled(channel VARCHAR, num DOUBLE, den DOUBLE, rate DOUBLE)")
        conn.execute("INSERT INTO profiled VALUES ('web',10,2,5),('store',12,3,4)")
        objects = [
            {
                "key": "profiled",
                "fqn": "main.profiled",
                "discriminator_profiles": [
                    {"column": "channel", "approved_values": ["web", "store"]}
                ],
            }
        ]
        columns = [
            {
                "name": name,
                "family": "metrics",
                "role": role,
                "description": "",
                "recompute_from": [],
                "evidence": "synthetic",
            }
            for name, role in (
                ("channel", "dimension"),
                ("num", "additive_measure"),
                ("den", "additive_measure"),
                ("rate", "non_additive_measure"),
            )
        ]
        rate = next(item for item in columns if item["name"] == "rate")
        rate["formula_operator"] = "ratio_of_sums"
        rate["formula_operands"] = ["num", "den"]

        class CountingDuckDBSource(DuckDBSource):
            def __init__(self, connection, specs):
                super().__init__(connection, specs)
                self.coverage_calls = []

            def column_coverage_by_slice(self, structural, column, discriminator, values):
                self.coverage_calls.append((column, discriminator))
                return super().column_coverage_by_slice(structural, column, discriminator, values)

        source = CountingDuckDBSource(conn, objects)
        structural = normalize_object_metadata(source.describe("profiled"))
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": ["channel"], "time_column": None, "limitations": []},
            }
        )
        entity = enrich_object(
            source,
            structural,
            fake,
            query_budget=0,
            formula_query_budget=2,
        )
        assert source.coverage_calls == [("den", "channel"), ("num", "channel")]
        by_column = {item["column"]: item for item in entity.formula_coverage}
        assert by_column["num"]["status"] == "measured"
        assert by_column["den"]["status"] == "measured"
        assert all(item["expected_slice_count"] == 2 for item in by_column.values())
        rate_semantic = next(item for item in entity.to_dict()["columns"] if item["name"] == "rate")
        assert rate_semantic["formula_proposals"][0]["coverage_status"] == "complete"

        # A query adapter returning two rows for one approved identity must
        # not make the count-only budget look like complete slice coverage.
        measured_coverage = source.column_coverage_by_slice

        def duplicate_one_slice(structural, column, discriminator, values):
            rows = measured_coverage(structural, column, discriminator, values)
            return [rows[0], rows[0]]

        source.column_coverage_by_slice = duplicate_one_slice
        duplicated = enrich_object(
            source,
            structural,
            fake,
            query_budget=0,
            formula_query_budget=2,
        )
        duplicate_rate = next(
            item for item in duplicated.to_dict()["columns"] if item["name"] == "rate"
        )
        assert duplicate_rate["formula_proposals"][0]["coverage_status"] == "unverified"
        assert all(item["status"] == "unverified" for item in duplicated.formula_coverage)

        def unidentified_slices(_structural, _column, _discriminator, _values):
            return [{"rows": 1, "non_null": 1}, {"rows": 1, "non_null": 1}]

        source.column_coverage_by_slice = unidentified_slices
        unidentified = enrich_object(
            source,
            structural,
            fake,
            query_budget=0,
            formula_query_budget=2,
        )
        unidentified_rate = next(
            item for item in unidentified.to_dict()["columns"] if item["name"] == "rate"
        )
        assert unidentified_rate["formula_proposals"][0]["coverage_status"] == "unverified"

        def conflicting_operand_domain(structural, column, discriminator, values):
            rows = measured_coverage(structural, column, discriminator, values)
            if column == "den":
                return [
                    {**rows[0], "slice": "web"},
                    {**rows[1], "slice": "unexpected"},
                ]
            return rows

        source.column_coverage_by_slice = conflicting_operand_domain
        conflicting = enrich_object(
            source,
            structural,
            fake,
            query_budget=0,
            formula_query_budget=2,
        )
        conflicting_rate = next(
            item for item in conflicting.to_dict()["columns"] if item["name"] == "rate"
        )
        assert conflicting_rate["formula_proposals"][0]["coverage_status"] == "partial"
        assert "unexpected" not in repr(conflicting.to_dict())
        conflicting_by_column = {row["column"]: row for row in conflicting.formula_coverage}
        assert conflicting_by_column["den"]["status"] == "unverified"
        assert conflicting_by_column["num"]["status"] == "measured"

        def approved_plus_unapproved(structural, column, discriminator, values):
            rows = measured_coverage(structural, column, discriminator, values)
            return rows + [
                {
                    "slice": "synthetic_private_unapproved_value",
                    "rows": 9,
                    "non_null": 9,
                    "private_payload": "must-not-persist",
                }
            ]

        source.column_coverage_by_slice = approved_plus_unapproved
        extra_unapproved = enrich_object(
            source,
            structural,
            fake,
            query_budget=0,
            formula_query_budget=2,
        )
        extra_rate = next(
            item for item in extra_unapproved.to_dict()["columns"] if item["name"] == "rate"
        )
        assert extra_rate["formula_proposals"][0]["coverage_status"] == "unverified"
        assert all(item["status"] == "unverified" for item in extra_unapproved.formula_coverage)
        serialized = repr(extra_unapproved.to_dict())
        assert "synthetic_private_unapproved_value" not in serialized
        assert "must-not-persist" not in serialized
    finally:
        conn.close()


def test_formula_proposal_marks_non_numeric_operand_schema_invalid(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE bad_formula(amount_text VARCHAR, rate DOUBLE)")
        conn.execute("INSERT INTO bad_formula VALUES ('not_numeric', 1)")
        objects = [{"key": "bad_formula", "fqn": "main.bad_formula"}]
        columns = [
            {
                "name": "amount_text",
                "family": "metrics",
                "role": "additive_measure",
                "description": "",
                "recompute_from": [],
                "evidence": "fixture",
            },
            {
                "name": "rate",
                "family": "metrics",
                "role": "non_additive_measure",
                "description": "",
                "recompute_from": ["amount_text"],
                "evidence": "untrusted proposal",
            },
        ]
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": ["amount_text"], "time_column": None, "limitations": []},
            }
        )
        structural = normalize_object_metadata(DuckDBSource(conn, objects).describe("bad_formula"))
        entity = enrich_object(DuckDBSource(conn, objects), structural, fake, query_budget=0)
        rate = next(item for item in entity.to_dict()["columns"] if item["name"] == "rate")
        assert rate["formula_proposals"][0]["operator"] == "unknown"
        assert rate["formula_proposals"][0]["schema_status"] == "invalid"
        assert rate["formula_proposals"][0]["approval_status"] == "not_approved"
    finally:
        conn.close()


def test_unsupported_formula_operator_is_rejected_by_strict_stage_schema():
    with pytest.raises(PydanticValidationError):
        FamilyColumnOutput.model_validate(
            {
                "name": "rate",
                "family": "metrics",
                "role": "non_additive_measure",
                "description": "",
                "recompute_from": ["numerator", "denominator"],
                "evidence": "synthetic",
                "formula_operator": "divide_by",
                "formula_operands": ["numerator", "denominator"],
            }
        )


@pytest.mark.parametrize("operands", [["rate"], ["amount", "amount"]])
def test_formula_self_and_duplicate_operands_fail_closed(tmp_path, operands):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE invalid_formula(amount DOUBLE, rate DOUBLE)")
        objects = [{"key": "invalid_formula", "fqn": "main.invalid_formula"}]
        columns = [
            {
                "name": name,
                "family": "metric",
                "role": role,
                "description": "",
                "recompute_from": operands if name == "rate" else [],
                "evidence": "synthetic test",
            }
            for name, role in (("amount", "additive_measure"), ("rate", "non_additive_measure"))
        ]
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": [], "time_column": None, "limitations": []},
            }
        )
        structural = normalize_object_metadata(
            DuckDBSource(conn, objects).describe("invalid_formula")
        )
        with pytest.raises(SemanticValidationError):
            enrich_object(DuckDBSource(conn, objects), structural, fake, query_budget=0)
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
