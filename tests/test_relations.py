"""Synthetic DuckDB tests for aggregate relationship validation."""

import duckdb
import json

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.enrichment import DeterministicFakeLLM
from semantic_context_engine.models import ColumnMeta, ObjectSnapshot
from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import LocalStorage
from semantic_context_engine.relations import (
    deterministic_candidates,
    measure_guidance_signature,
    validate_candidates,
)
from semantic_context_engine.sources.duckdb import DuckDBSource


def _objects(source, keys):
    return {key: normalize_object_metadata(source.describe(key)) for key in keys}


def test_measure_guidance_signature_tracks_formula_operator_and_ordered_operands():
    entities = {
        "fact": {
            "grain": ["day", "store_id"],
            "grain_check": {"status": "verified"},
            "columns": [
                {
                    "name": "rate",
                    "role": "non_additive_measure",
                    "recompute_from": ["revenue", "orders"],
                    "formula_choice_status": "unique_full_coverage",
                    "formula_proposals": [
                        {
                            "operator": "ratio_of_sums",
                            "operands": ["revenue", "orders"],
                            "proposal_status": "proposed",
                            "schema_status": "valid",
                            "coverage_status": "complete",
                            "numerical_evidence_status": "not_measured",
                            "approval_status": "not_approved",
                        }
                    ],
                }
            ],
        },
        "stores": {"grain": ["store_id"], "grain_check": {"status": "verified"}, "columns": []},
    }
    signature = measure_guidance_signature("fact", "stores", entities, {})

    reversed_operands = json.loads(json.dumps(entities))
    reversed_operands["fact"]["columns"][0]["formula_proposals"][0]["operands"] = [
        "orders",
        "revenue",
    ]
    assert measure_guidance_signature("fact", "stores", reversed_operands, {}) != signature

    changed_operator = json.loads(json.dumps(entities))
    changed_operator["fact"]["columns"][0]["formula_proposals"][0]["operator"] = "unknown"
    assert measure_guidance_signature("fact", "stores", changed_operator, {}) != signature

    override = {
        "fact": {
            "columns": {
                "rate": {
                    "formula": {
                        "aggregation": "ratio_of_sums",
                        "recompute_from": ["revenue", "orders"],
                    }
                }
            }
        }
    }
    assert measure_guidance_signature("fact", "stores", entities, override) != signature


def test_relationship_metrics_and_verdicts_use_aggregate_query(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(store_id VARCHAR, day DATE, amount DOUBLE)")
        conn.execute(
            "INSERT INTO sales VALUES ('abc-1','2026-01-01',10),('ABC1','2026-01-02',20),('missing','2026-01-03',4)"
        )
        conn.execute("CREATE TABLE stores(store_id VARCHAR, region VARCHAR)")
        conn.execute("INSERT INTO stores VALUES ('ABC1','north'),('other','south')")
        conn.execute("CREATE TABLE targets(store_id VARCHAR, day DATE, target DOUBLE)")
        conn.execute("INSERT INTO targets VALUES ('ABC1','2026-01-01',1),('ABC1','2026-01-02',2)")
        specs = [{"key": k, "fqn": f"main.{k}"} for k in ("sales", "stores", "targets")]
        source = DuckDBSource(conn, specs)
        objects = _objects(source, ["sales", "stores", "targets"])
        candidates = deterministic_candidates(objects)
        sales_stores = next(
            c for c in candidates if {c["source"], c["target"]} == {"sales", "stores"}
        )
        # Simulated LLM proposal is subjected to the same validator; its injected
        # verdict is ignored and cannot become accepted by assertion alone.
        llm_proposal = {
            "source": "sales",
            "target": "targets",
            "source_keys": ["store_id"],
            "target_keys": ["store_id"],
            "origin": "llm",
            "type": "join",
            "verdict": "accepted",
        }
        results = validate_candidates(
            source,
            objects,
            [sales_stores, llm_proposal],
            min_match_rate=0.49,
            query_budget_per_pair=1,
            entities={
                "sales": {
                    "grain": ["store_id", "day"],
                    "grain_check": {"status": "verified"},
                },
                "targets": {
                    "grain": ["store_id"],
                    "grain_check": {"status": "verified"},
                },
            },
        )
        safe = next(r for r in results if r["target"] == "stores")
        assert safe["metrics"]["source_match_rate"] == 0.5, safe
        assert safe["metrics"]["target_match_rate"] == 0.5, safe
        assert safe["metrics"]["cardinality"] == "N:1" and safe["metrics"]["fanout"] == 2 / 3, safe
        # Distinct raw text keys ('abc-1' and 'ABC1') collapse to the same
        # normalized value, so apparent match evidence is unsafe to serve.
        assert safe["verdict"] == "not_checked" and safe["served"] is False, safe
        assert safe["metrics"]["normalization_collision"] is True, safe
        edge = validate_candidates(
            source, objects, [sales_stores], min_match_rate=0.5, query_budget_per_pair=1
        )[0]
        assert edge["verdict"] == "not_checked" and edge["served"] is False, edge
        assert edge["metrics"]["normalization_collision"] is True, edge
        unsafe = next(r for r in results if r["target"] == "targets")
        assert unsafe["origin"] == "llm" and unsafe["verdict"] == "not_checked", unsafe
        assert unsafe["served"] is False and unsafe["metrics"]["fanout"] > 1, unsafe
        assert unsafe["metrics"]["normalization_collision"] is True, unsafe

        forbidden = validate_candidates(
            source,
            objects,
            [sales_stores],
            min_match_rate=0.49,
            query_budget_per_pair=1,
            forbidden_pairs={frozenset(("sales", "stores"))},
        )[0]
        assert forbidden["verdict"] == "rejected" and not forbidden["metrics"], forbidden
    finally:
        conn.close()


def test_relationship_threshold_budget_temporal_and_public_sync(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(store_id INTEGER, day DATE)")
        conn.execute("INSERT INTO sales VALUES (1,'2026-01-01'),(2,'2026-01-02')")
        conn.execute("CREATE TABLE stores(store_id INTEGER, day DATE)")
        conn.execute("INSERT INTO stores VALUES (9,'2026-01-01')")
        specs = [{"key": k, "fqn": f"main.{k}"} for k in ("sales", "stores")]
        source = DuckDBSource(conn, specs)
        objects = _objects(source, ["sales", "stores"])
        cand = deterministic_candidates(objects)
        assert not any(c["source_keys"] == ["day"] for c in cand), cand
        assert any(c["source_keys"] == ["store_id", "day"] for c in cand), cand
        cand = [c for c in cand if c["source_keys"] == ["store_id"]]
        below = validate_candidates(
            source, objects, cand, min_match_rate=0.8, query_budget_per_pair=1
        )[0]
        assert below["verdict"] == "below_threshold" and not below["served"], below
        untested = validate_candidates(
            source, objects, cand, min_match_rate=0.5, query_budget_per_pair=0
        )[0]
        assert untested["verdict"] == "not_checked" and not untested["metrics"], untested

        cfg = SemanticConfig(
            {
                "namespace": "relations",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
                "relations": {"min_match_rate": 0.8},
            }
        )
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source)
        report = engine.sync(relations=True)
        assert report["status"] == "dry_run", report
        assert report["relations"]["below_threshold"] == 1, report
        assert registry.load_active() is None
        published = engine.sync(publish=True, relations=True)
        assert (
            published["status"] == "published" and published["relations"]["below_threshold"] == 1
        ), published
        persisted = registry.load_semantic()
        assert persisted["relationships"][0]["verdict"] == "below_threshold", persisted
    finally:
        conn.close()


def test_public_relations_stage_revalidates_llm_proposal(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE left_side(left_key INTEGER)")
        conn.execute("INSERT INTO left_side VALUES (1),(2)")
        conn.execute("CREATE TABLE right_side(right_key INTEGER)")
        conn.execute("INSERT INTO right_side VALUES (9)")
        objects = [
            {"key": "left", "fqn": "main.left_side"},
            {"key": "right", "fqn": "main.right_side"},
        ]
        cfg = SemanticConfig(
            {
                "namespace": "relation_llm",
                "source": {"type": "duckdb"},
                "objects": objects,
                "storage": {"uri": str(tmp_path)},
                "relations": {"min_match_rate": 0.5},
            }
        )
        fake = DeterministicFakeLLM(
            {
                "relations": {
                    "proposals": [
                        {
                            "source": "left",
                            "target": "right",
                            "source_keys": ["left_key"],
                            "target_keys": ["right_key"],
                        }
                    ],
                    "annotations": [],
                }
            }
        )
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(
            cfg, registry=registry, source=DuckDBSource(conn, objects), llm=fake
        )
        report = engine.sync(relations=True)
        rel = report["relations"]["items"][0]
        assert fake.calls == ["relations"]
        assert (
            rel["origin"] == "llm"
            and rel["verdict"] == "below_threshold"
            and rel["served"] is False
        ), rel
        assert rel["metrics"]["source_match_rate"] == 0 and rel["metrics"]["target_match_rate"] == 0
    finally:
        conn.close()


def test_lineage_is_not_query_validated_and_flags_environment_mismatch():
    from semantic_context_engine.models import ObjectSnapshot

    base = ObjectSnapshot("base", "prod.gold.model", "VIEW", dependencies=set())
    view = ObjectSnapshot("view", "dev.gold.model", "VIEW", dependencies=set())
    objects = {"base": base, "view": view}
    candidates = deterministic_candidates(objects)
    lineage = next(c for c in candidates if c["type"] == "lineage")
    result = validate_candidates(
        None, objects, [lineage], min_match_rate=0.5, query_budget_per_pair=5
    )[0]
    assert result["verdict"] == "not_checked" and result["environment_mismatch"] is True, result
    assert result["metrics"] == {}


def test_normalized_name_collisions_are_omitted_without_arbitrary_choice():
    left = ObjectSnapshot(
        "left",
        "main.left",
        "TABLE",
        columns={
            "store-id": ColumnMeta("store-id", "INTEGER"),
            "store_id": ColumnMeta("store_id", "INTEGER"),
            "region": ColumnMeta("region", "VARCHAR"),
        },
    )
    right = ObjectSnapshot(
        "right",
        "main.right",
        "TABLE",
        columns={
            "storeid": ColumnMeta("storeid", "INTEGER"),
            "region": ColumnMeta("region", "VARCHAR"),
        },
    )
    candidates = deterministic_candidates({"left": left, "right": right})
    join = next(c for c in candidates if c["type"] == "join")
    assert join["source_keys"] == ["region"] and join["target_keys"] == ["region"], join


def test_duplicate_relationship_keys_fail_closed_before_query():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE l(k INTEGER)")
        conn.execute("INSERT INTO l VALUES (1)")
        conn.execute("CREATE TABLE r(k INTEGER)")
        conn.execute("INSERT INTO r VALUES (1)")
        specs = [{"key": "l", "fqn": "main.l"}, {"key": "r", "fqn": "main.r"}]
        source = DuckDBSource(conn, specs)
        objects = _objects(source, ["l", "r"])
        calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (calls.append(args), real(*args))[1]
        candidate = {
            "source": "l",
            "target": "r",
            "source_keys": ["k", "k"],
            "target_keys": ["k", "k"],
            "origin": "llm",
            "type": "join",
        }
        result = validate_candidates(
            source, objects, [candidate], min_match_rate=0.5, query_budget_per_pair=1
        )[0]
        assert result["verdict"] == "not_checked" and "duplicate" in result["caution"], result
        assert calls == [], calls
    finally:
        conn.close()


def test_public_sync_query_count_is_bounded_by_pair_cap(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        for name in ("a", "b", "c"):
            conn.execute(f"CREATE TABLE {name}(id INTEGER)")
            conn.execute(f"INSERT INTO {name} VALUES (1)")
        specs = [{"key": name, "fqn": f"main.{name}"} for name in ("a", "b", "c")]
        cfg = SemanticConfig(
            {
                "namespace": "query_cap",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
                "relations": {"max_pairs_per_run": 1, "query_budget_per_pair": 1},
            }
        )
        source = DuckDBSource(conn, specs)
        calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (calls.append(args), real(*args))[1]
        report = SemanticEngine(cfg, source=source).sync(publish=True, relations=True)
        assert report["relations"]["pairs_computed"] == 1, report
        assert len(calls) == 1, len(calls)
    finally:
        conn.close()


def test_d27_reuses_unchanged_pairs_and_recomputes_on_demand_or_impact(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        for name, column in (
            ("a", "store_id"),
            ("b", "store_id"),
            ("c", "account_id"),
            ("d", "account_id"),
        ):
            conn.execute(f"CREATE TABLE {name}({column} INTEGER)")
            conn.execute(f"INSERT INTO {name} VALUES (1)")
        specs = [{"key": name, "fqn": f"main.{name}"} for name in ("a", "b", "c", "d")]
        cfg = SemanticConfig(
            {
                "namespace": "d27_reuse",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
                "relations": {"max_pairs_per_run": 50, "query_budget_per_pair": 1},
            }
        )
        source = DuckDBSource(conn, specs)
        query_calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (
            query_calls.append(args),
            real(*args),
        )[1]

        class SpyLLM:
            model_name = "spy"
            prompt_version = "test"

            def __init__(self):
                self.calls = []

            def generate(self, stage, context, schema, **kwargs):
                self.calls.append((stage, context))
                return {"proposals": [], "annotations": []} if stage == "relations" else {}

        llm = SpyLLM()
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source, llm=llm)

        first = engine.sync(publish=True, relations=True)
        assert (
            first["relations"]["pairs_computed"] == 2
            and first["relations"]["aggregate_queries"] == 2
        )
        assert len(query_calls) == 2 and [stage for stage, _ in llm.calls] == ["relations"]
        first_version = registry.load_active().version
        first_data = registry.load_semantic(first_version)
        first_pairs = [r for r in first_data["relationships"] if r["verdict"] == "accepted"]
        assert len(first_pairs) == 2

        query_calls.clear()
        llm.calls.clear()
        second = engine.sync(publish=True, relations=True)
        assert second["status"] == "no_changes" and second["relations"]["pairs_carried"] == 2, (
            second
        )
        assert (
            second["relations"]["pairs_computed"] == 0
            and second["relations"]["aggregate_queries"] == 0
        )
        assert not query_calls and not llm.calls
        assert registry.load_active().version == first_version
        assert registry.load_semantic()["relationships"] == first_data["relationships"]

        recompute = engine.sync(publish=True, relations=True, recompute_relations=True)
        assert (
            recompute["relations"]["pairs_computed"] == 2
            and recompute["relations"]["pairs_carried"] == 0
        )
        assert recompute["relations"]["aggregate_queries"] == 2 and len(query_calls) == 2
        assert len(llm.calls) == 1
        assert (
            recompute["status"] == "no_changes" and registry.load_active().version == first_version
        )

        # A structural change in A invalidates only the A-B pair.
        conn.execute("ALTER TABLE a ADD COLUMN note VARCHAR")
        query_calls.clear()
        llm.calls.clear()
        changed = engine.sync(publish=True, relations=True)
        assert (
            changed["relations"]["pairs_computed"] == 1
            and changed["relations"]["pairs_carried"] == 1
        ), changed
        assert changed["relations"]["aggregate_queries"] == 1 and len(query_calls) == 1
        assert len(llm.calls) == 1
        changed_data = registry.load_semantic()
        cd_before = next(
            r for r in first_data["relationships"] if {r["source"], r["target"]} == {"c", "d"}
        )
        cd_changed = next(
            r for r in changed_data["relationships"] if {r["source"], r["target"]} == {"c", "d"}
        )
        assert cd_changed == cd_before, (cd_before, cd_changed)

        # A relevant forbidden override invalidates A-B only and suppresses its data query.
        registry.save_overrides(
            {
                "schema_version": 1,
                "relationships": [
                    {
                        "id": "forbid-a-b",
                        "type": "forbidden",
                        "source": "a",
                        "target": "b",
                        "source_columns": [],
                        "target_columns": [],
                        "reason": "human exclusion",
                    }
                ],
            }
        )
        query_calls.clear()
        llm.calls.clear()
        overridden = engine.sync(publish=True, relations=True)
        ab = next(
            r for r in overridden["relations"]["items"] if {r["source"], r["target"]} == {"a", "b"}
        )
        assert ab["verdict"] == "rejected" and "forbidden" in ab["caution"]
        assert (
            overridden["relations"]["pairs_computed"] == 1
            and overridden["relations"]["pairs_carried"] == 1
        )
        assert overridden["relations"]["aggregate_queries"] == 0 and not query_calls
        assert len(llm.calls) == 1
        overridden_data = registry.load_semantic()
        cd_overridden = next(
            r for r in overridden_data["relationships"] if {r["source"], r["target"]} == {"c", "d"}
        )
        assert cd_overridden == cd_changed, (cd_changed, cd_overridden)

        registry.save_overrides({"schema_version": 1, "relationships": []})
        query_calls.clear()
        llm.calls.clear()
        override_removed = engine.sync(publish=True, relations=True)
        ab = next(
            r
            for r in override_removed["relations"]["items"]
            if {r["source"], r["target"]} == {"a", "b"}
        )
        assert (
            ab["verdict"] == "accepted" and override_removed["relations"]["aggregate_queries"] == 1
        )
        assert len(query_calls) == 1 and len(llm.calls) == 1

        # Remove D from the allowlist: its old relation must not survive.
        cfg.object_keys = ("a", "b", "c")
        source._objects.pop("d")
        removed = engine.sync(publish=True, relations=True)
        assert "d" in removed["removed"]
        assert all(
            "d" not in {r["source"], r["target"]} for r in registry.load_semantic()["relationships"]
        )
    finally:
        conn.close()


def test_v3_grain_change_invalidates_preaggregation_guidance_and_reuses_metrics(tmp_path):
    """Changed grain removes conditional advice while retaining measured join work."""
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(store_id INTEGER, sale_month DATE, revenue DOUBLE)")
        conn.execute("INSERT INTO sales VALUES (1, '2026-01-01', 10), (2, '2026-01-01', 20)")
        conn.execute("CREATE TABLE targets(store_id INTEGER, target_month DATE, target DOUBLE)")
        conn.execute(
            "INSERT INTO targets VALUES "
            "(1, '2026-01-01', 12), (1, '2026-02-01', 14), "
            "(2, '2026-01-01', 22), (2, '2026-02-01', 24)"
        )
        specs = [{"key": key, "fqn": f"main.{key}"} for key in ("sales", "targets")]
        cfg = SemanticConfig(
            {
                "namespace": "grain_guidance_refresh",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
                "relations": {"query_budget_per_pair": 8},
            }
        )
        source = DuckDBSource(conn, specs)
        metric_calls = []
        relationship_metrics = source.relationship_metrics
        source.relationship_metrics = lambda *args, **kwargs: (
            metric_calls.append((args, kwargs)),
            relationship_metrics(*args, **kwargs),
        )[1]

        class GrainChangeLLM(DeterministicFakeLLM):
            include_sales_month = False

            def generate(self, stage, context, schema, *, timeout_seconds=30):
                if stage == "synthesis":
                    self.calls.append(stage)
                    key = context["key"]
                    grain = (
                        ["store_id", "sale_month"]
                        if key == "sales" and self.include_sales_month
                        else ["store_id"]
                        if key == "sales"
                        else ["store_id", "target_month"]
                    )
                    return {
                        "grain": grain,
                        "time_column": "sale_month" if key == "sales" else "target_month",
                        "limitations": [],
                    }
                return super().generate(stage, context, schema, timeout_seconds=timeout_seconds)

        llm = GrainChangeLLM()
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source, llm=llm)
        first = engine.sync(publish=True, enrich=True, relations=True)
        assert first["status"] == "published", first
        initial_semantic = registry.load_semantic()
        assert initial_semantic["entities"]["sales"]["grain"] == ["store_id"]
        assert initial_semantic["entities"]["sales"]["grain_check"]["status"] == "verified"
        assert initial_semantic["entities"]["targets"]["grain"] == [
            "store_id",
            "target_month",
        ]
        assert initial_semantic["entities"]["targets"]["grain_check"]["status"] == "verified"
        initial = next(
            row
            for row in initial_semantic["relationships"]
            if {row["source"], row["target"]} == {"sales", "targets"}
            and row.get("type") == "join"
            and row.get("source_keys") == ["store_id"]
            and row.get("target_keys") == ["store_id"]
        )
        assert "aggregation_safety" in initial, initial
        assert initial["aggregation_safety"]["recommended_preaggregation"] is None
        assert initial["aggregation_safety"]["status"] == "not_established"
        assert initial["aggregate_first"] is None
        initial_metric_call_count = len(metric_calls)
        assert initial_metric_call_count >= 1

        # Simulate a catalog written by the previous unsafe implementation.
        # Its signature matches current roles/grains, so signature-only
        # invalidation would incorrectly keep the generic recommendation.
        initial["aggregate_first"] = "targets"
        initial["recommended_preaggregation"] = {"side": "targets"}
        initial["aggregation_safety"] = {
            "status": "conditional",
            "recommended_preaggregation": {"side": "targets"},
            "measure_specific_safety": "not_established",
        }
        initial["aggregation_guidance_signature"] = measure_guidance_signature(
            initial["source"],
            initial["target"],
            initial_semantic["entities"],
            {},
        )
        # Older catalogs could merge model-authored caution into the same
        # field as deterministic warnings without persisting its origin.
        legacy_caution = "Legacy caution with unknown authorship"
        initial["caution"] = legacy_caution
        initial["answers"] = []
        initial.pop("llm_annotations_status", None)
        active = registry.load_active()
        registry.storage.write_json(
            f"{cfg.namespace}/snapshots/{active.version}/semantic.json", initial_semantic
        )

        reused_legacy = engine.sync(publish=True, enrich=False, relations=True)
        assert reused_legacy["relations"]["aggregate_queries"] == 0, reused_legacy
        assert len(metric_calls) == initial_metric_call_count, metric_calls
        sanitized_legacy = next(
            row
            for row in registry.load_semantic()["relationships"]
            if {row["source"], row["target"]} == {"sales", "targets"}
            and row.get("type") == "join"
            and row.get("source_keys") == ["store_id"]
            and row.get("target_keys") == ["store_id"]
        )
        assert sanitized_legacy["metrics"] == initial["metrics"]
        assert sanitized_legacy.get("llm_annotations_status") is None
        assert legacy_caution in sanitized_legacy["caution"]
        assert sanitized_legacy["aggregate_first"] is None
        assert sanitized_legacy["aggregation_safety"]["recommended_preaggregation"] is None
        assert sanitized_legacy["aggregation_safety"]["status"] == "not_established"

        tool = engine.load_view(ttl_seconds=600).as_tool()
        before_runtime = tool(["sales", "targets"])
        before_relation = next(
            row
            for row in before_runtime["data"]["cruzamentos_entre_eles"]
            if row["tipo"] == "join"
            and row["chaves_origem"] == ["store_id"]
            and row["chaves_destino"] == ["store_id"]
        )
        assert before_relation["agregar_antes"] is None, before_relation
        assert before_relation["anotacoes_llm_status"] == "indeterminate", before_relation
        assert legacy_caution in before_relation["cuidado"]

        # Both grains remain verified, but adding sale_month means the target
        # pre-aggregation proposal no longer matches the current source grain.
        llm.include_sales_month = True
        changed = engine.sync(publish=True, enrich=True, relations=True, recompile=True)
        assert changed["status"] in {"published", "no_changes"}, changed
        assert changed["relations"]["aggregate_queries"] == 0, changed["relations"]
        assert changed["relations"]["pairs_carried"] >= 1, changed["relations"]
        assert len(metric_calls) == initial_metric_call_count, metric_calls

        refreshed = next(
            row
            for row in registry.load_semantic()["relationships"]
            if {row["source"], row["target"]} == {"sales", "targets"}
            and row.get("type") == "join"
            and row.get("source_keys") == ["store_id"]
            and row.get("target_keys") == ["store_id"]
        )
        refreshed_entities = registry.load_semantic()["entities"]
        assert refreshed_entities["sales"]["grain"] == ["store_id", "sale_month"]
        assert refreshed_entities["sales"]["grain_check"]["status"] == "verified"
        assert refreshed["metrics"] == initial["metrics"]
        assert refreshed["aggregate_first"] is None
        assert refreshed["aggregation_safety"]["recommended_preaggregation"] is None
        assert refreshed["aggregation_safety"]["status"] == "stale"

        after_runtime = tool(["sales", "targets"])
        after_relation = next(
            row
            for row in after_runtime["data"]["cruzamentos_entre_eles"]
            if row["tipo"] == "join"
            and row["chaves_origem"] == ["store_id"]
            and row["chaves_destino"] == ["store_id"]
        )
        assert after_relation["agregar_antes"] is None, after_relation
        assert after_relation["aggregation_safety"]["recommended_preaggregation"] is None
        assert after_relation["aggregation_safety"]["status"] == "stale"
        assert len(metric_calls) == initial_metric_call_count, metric_calls
    finally:
        conn.close()


def test_snapshot_inventory_keeps_valid_directional_joins_without_generic_preaggregation():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE stores(store_id INTEGER)")
        conn.execute("INSERT INTO stores VALUES (1), (2)")
        conn.execute("CREATE TABLE products(product_id INTEGER)")
        conn.execute("INSERT INTO products VALUES (10), (20)")
        conn.execute(
            "CREATE TABLE daily_inventory("
            "day DATE, store_id INTEGER, product_id INTEGER, "
            "snapshot_at TIMESTAMP, on_hand INTEGER)"
        )
        conn.execute(
            "INSERT INTO daily_inventory VALUES "
            "('2026-01-01', 1, 10, '2026-01-02 00:00:00', 5), "
            "('2026-01-01', 1, 10, '2026-01-03 00:00:00', 3), "
            "('2026-01-01', 2, 20, '2026-01-02 00:00:00', 7), "
            "('2026-01-01', 2, 20, '2026-01-03 00:00:00', 4)"
        )
        keys = ("stores", "products", "daily_inventory")
        specs = [{"key": key, "fqn": f"main.{key}"} for key in keys]
        source = DuckDBSource(conn, specs)
        objects = _objects(source, keys)
        candidates = [
            {
                "source": "daily_inventory",
                "target": "stores",
                "source_keys": ["store_id"],
                "target_keys": ["store_id"],
                "type": "join",
            },
            {
                "source": "stores",
                "target": "daily_inventory",
                "source_keys": ["store_id"],
                "target_keys": ["store_id"],
                "type": "join",
            },
            {
                "source": "daily_inventory",
                "target": "products",
                "source_keys": ["product_id"],
                "target_keys": ["product_id"],
                "type": "join",
            },
            {
                "source": "products",
                "target": "daily_inventory",
                "source_keys": ["product_id"],
                "target_keys": ["product_id"],
                "type": "join",
            },
        ]
        entities = {
            "stores": {"grain": ["store_id"], "grain_check": {"status": "verified"}},
            "products": {"grain": ["product_id"], "grain_check": {"status": "verified"}},
            "daily_inventory": {
                "grain": ["day", "store_id", "product_id", "snapshot_at"],
                "grain_check": {"status": "verified"},
                "columns": [{"name": "on_hand", "role": "additive_measure"}],
            },
        }

        results = validate_candidates(
            source,
            objects,
            candidates,
            min_match_rate=0.99,
            query_budget_per_pair=2,
            entities=entities,
        )

        by_direction = {(row["source"], row["target"]): row for row in results}
        for dimension in ("stores", "products"):
            forward = by_direction[("daily_inventory", dimension)]
            reverse = by_direction[(dimension, "daily_inventory")]
            assert forward["verdict"] == "accepted" and forward["served"] is True, forward
            assert reverse["verdict"] == "warning_one_to_many" and reverse["served"] is True, (
                reverse
            )
            assert forward["metrics"]["source_match_rate"] == 1.0
            assert forward["metrics"]["target_match_rate"] == 1.0
            assert forward["metrics"]["source_fanout"] == 1.0
            assert forward["metrics"]["target_fanout"] == 2.0
            assert reverse["metrics"]["source_fanout"] == 2.0
            assert reverse["metrics"]["target_fanout"] == 1.0
            for row in (forward, reverse):
                assert row["aggregate_first"] is None, row
                assert row["aggregation_safety"]["status"] == "not_established", row
                assert row["aggregation_safety"]["recommended_preaggregation"] is None, row
                assert row["aggregation_safety"]["measure_specific_safety"] == "not_established", (
                    row
                )

        unverified_entities = {
            **entities,
            "daily_inventory": {
                **entities["daily_inventory"],
                "grain_check": {"status": "not_established"},
            },
        }
        unverified = validate_candidates(
            source,
            objects,
            candidates,
            min_match_rate=0.99,
            query_budget_per_pair=2,
            entities=unverified_entities,
        )
        assert all(row["served"] is True for row in unverified), unverified
        assert all(row["aggregate_first"] is None for row in unverified), unverified
        assert all(
            row["aggregation_safety"]["recommended_preaggregation"] is None for row in unverified
        ), unverified
    finally:
        conn.close()


def test_d27_llm_failure_keeps_active_snapshot_and_human_override(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        for name in ("a", "b"):
            conn.execute(f"CREATE TABLE {name}(store_id INTEGER)")
            conn.execute(f"INSERT INTO {name} VALUES (1)")
        specs = [{"key": name, "fqn": f"main.{name}"} for name in ("a", "b")]
        cfg = SemanticConfig(
            {
                "namespace": "d27_llm_failure",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
            }
        )

        class FlakyLLM:
            model_name = "spy"
            prompt_version = "test"
            fail = False

            def __init__(self):
                self.calls = []

            def generate(self, stage, context, schema, **kwargs):
                self.calls.append(stage)
                if self.fail:
                    raise RuntimeError("synthetic LLM outage")
                return {"proposals": [], "annotations": []} if stage == "relations" else {}

        llm = FlakyLLM()
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=DuckDBSource(conn, specs), llm=llm)
        initial = engine.sync(publish=True, relations=True)
        assert initial["status"] == "published", initial
        active_before = registry.load_active()
        semantic_before = registry.load_semantic(active_before.version)
        overrides = {
            "schema_version": 1,
            "relationships": [
                {
                    "id": "human-note",
                    "type": "forbidden",
                    "source": "a",
                    "target": "b",
                    "source_columns": [],
                    "target_columns": [],
                    "reason": "retain this human decision",
                }
            ],
        }
        registry.save_overrides(overrides)
        llm.calls.clear()
        llm.fail = True
        conn.execute("ALTER TABLE a ADD COLUMN note VARCHAR")
        failed = engine.sync(publish=True, relations=True)
        assert failed["status"] == "failed", failed
        assert failed["failed"]["relations"] == "provider_failed", failed
        assert llm.calls == ["relations", "relations"], llm.calls  # one bounded retry
        active_after = registry.load_active()
        assert active_after.version == active_before.version
        assert registry.load_semantic(active_after.version) == semantic_before
        assert registry.load_overrides() == overrides
    finally:
        conn.close()


def test_d27_budget_deferred_pairs_are_unserved_and_reprocessed(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        for name in ("a", "b", "c"):
            conn.execute(f"CREATE TABLE {name}(store_id INTEGER)")
            conn.execute(f"INSERT INTO {name} VALUES (1)")
        specs = [{"key": name, "fqn": f"main.{name}"} for name in ("a", "b", "c")]
        cfg = SemanticConfig(
            {
                "namespace": "d27_deferred",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
                "relations": {"max_pairs_per_run": 50, "query_budget_per_pair": 1},
            }
        )
        source = DuckDBSource(conn, specs)
        query_calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (
            query_calls.append(args),
            real(*args),
        )[1]

        class SpyLLM:
            model_name = "spy"
            prompt_version = "test"

            def __init__(self):
                self.calls = []

            def generate(self, stage, context, schema, **kwargs):
                self.calls.append((stage, tuple(sorted(context["objects"]))))
                return {"proposals": [], "annotations": []} if stage == "relations" else {}

        llm = SpyLLM()
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source, llm=llm)
        first = engine.sync(publish=True, relations=True)
        assert first["relations"]["pairs_computed"] == 3
        assert first["relations"]["pairs_deferred_budget"] == 0
        assert len(query_calls) == 3 and len(llm.calls) == 1

        # Changing A invalidates both A-B and A-C, but the configured cap
        # admits one. The other prior result must be marked unusable and stay
        # absent from the cache so a later run can retry it.
        cfg.relation_max_pairs = 1
        conn.execute("ALTER TABLE a ADD COLUMN note VARCHAR")
        query_calls.clear()
        llm.calls.clear()
        deferred = engine.sync(publish=True, relations=True)
        assert deferred["relations"]["pairs_computed"] == 1
        assert deferred["relations"]["pairs_deferred_budget"] == 1
        assert len(query_calls) == 1 and len(llm.calls) == 1
        not_served = [
            r
            for r in deferred["relations"]["items"]
            if r["verdict"] == "not_checked"
            and r["served"] is False
            and "budget was exhausted" in r["caution"]
        ]
        assert len(not_served) == 1, deferred["relations"]["items"]
        deferred_pair = frozenset((not_served[0]["source"], not_served[0]["target"]))
        semantic_deferred = registry.load_semantic()
        assert deferred_pair.isdisjoint({"a"}) is False
        assert deferred_pair not in {
            frozenset(json.loads(token)) for token in semantic_deferred["relationship_cache"]
        }

        # Raise the cap. Missing cache signature makes the still affected pair
        # eligible again; it is queried and the stale not_checked item vanishes.
        cfg.relation_max_pairs = 50
        query_calls.clear()
        llm.calls.clear()
        retried = engine.sync(publish=True, relations=True)
        assert retried["relations"]["pairs_computed"] == 1, retried["relations"]
        assert retried["relations"]["pairs_deferred_budget"] == 0
        assert len(query_calls) == 1 and len(llm.calls) == 1
        assert not any(
            frozenset((r["source"], r["target"])) == deferred_pair
            and r["verdict"] == "not_checked"
            and not r["served"]
            for r in retried["relations"]["items"]
        )
        persisted = registry.load_semantic()
        retried_item = next(
            r
            for r in persisted["relationships"]
            if frozenset((r["source"], r["target"])) == deferred_pair
        )
        assert retried_item["verdict"] != "not_checked" and retried_item["served"] is True
        assert len(persisted["relationship_cache"]) == 3
    finally:
        conn.close()


def test_declared_foreign_key_candidate_still_requires_aggregate_validation(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO parent VALUES (1)")
        conn.execute("CREATE TABLE child(parent_id INTEGER REFERENCES parent(id))")
        conn.execute("INSERT INTO child VALUES (1)")
        specs = [
            {"key": "child", "fqn": "main.child"},
            {"key": "parent", "fqn": "main.parent"},
        ]
        cfg = SemanticConfig(
            {
                "namespace": "declared_fk",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
            }
        )
        source = DuckDBSource(conn, specs)
        calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (calls.append(args), real(*args))[1]
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        report = SemanticEngine(cfg, registry=registry, source=source).sync(
            publish=True, relations=True
        )
        item = next(r for r in report["relations"]["items"] if r["origin"] == "declared")
        assert (item["source"], item["target"]) == ("child", "parent"), item
        assert item["verdict"] == "accepted" and item["served"] is True and item["metrics"], item
        assert len(calls) == 1, len(calls)
        persisted = registry.load_active()
        loaded = registry.load_snapshot(persisted.version)
        assert loaded.objects["child"].declared_constraints == [
            {
                "type": "foreign_key",
                "columns": ["parent_id"],
                "target": "parent",
                "target_columns": ["id"],
            }
        ]
    finally:
        conn.close()


def test_declared_constraint_false_positive_is_rejected_by_data_and_forbidden_skips_query(
    tmp_path,
):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE child(parent_id INTEGER)")
        conn.execute("INSERT INTO child VALUES (9),(10)")
        conn.execute("CREATE TABLE parent(id INTEGER)")
        conn.execute("INSERT INTO parent VALUES (1),(2)")
        specs = [
            {"key": "child", "fqn": "main.child"},
            {"key": "parent", "fqn": "main.parent"},
        ]
        base = DuckDBSource(conn, specs)

        class DeclaredSource:
            def __getattr__(self, name):
                return getattr(base, name)

            def describe_many(self, keys=None):
                result = base.describe_many(keys)
                result["child"]["declared_constraints"] = [
                    {
                        "type": "foreign_key",
                        "columns": ["parent_id"],
                        "target": "parent",
                        "target_columns": ["id"],
                    }
                ]
                return result

        source = DeclaredSource()
        cfg = SemanticConfig(
            {
                "namespace": "declared_false_positive",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
                "relations": {"min_match_rate": 0.5},
            }
        )
        calls = []
        real = base.relationship_metrics
        base.relationship_metrics = lambda *args: (calls.append(args), real(*args))[1]
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source)
        report = engine.sync(publish=True, relations=True)
        item = next(r for r in report["relations"]["items"] if r["origin"] == "declared")
        assert item["verdict"] == "below_threshold" and item["served"] is False, item
        assert item["metrics"]["source_match_rate"] == 0 and len(calls) == 1

        registry.save_overrides(
            {
                "schema_version": 1,
                "relationships": [
                    {
                        "id": "forbid",
                        "type": "forbidden",
                        "source": "child",
                        "target": "parent",
                        "source_columns": [],
                        "target_columns": [],
                        "reason": "human exclusion",
                    }
                ],
            }
        )
        calls.clear()
        forbidden = engine.sync(relations=True)
        item = next(
            r
            for r in forbidden["relations"]["items"]
            if {r["source"], r["target"]} == {"child", "parent"}
        )
        assert item["verdict"] == "rejected" and "forbidden" in item["caution"], item
        assert calls == [], calls
    finally:
        conn.close()


def test_invalid_declared_constraints_fail_normalization():
    base = {
        "key": "child",
        "fqn": "main.child",
        "object_type": "TABLE",
        "columns": {"parent_id": "INTEGER"},
    }
    for invalid in (
        [
            {
                "type": "foreign_key",
                "columns": ["missing"],
                "target": "parent",
                "target_columns": ["id"],
            }
        ],
        [
            {
                "type": "foreign_key",
                "columns": ["parent_id"],
                "target": "parent",
                "target_columns": [],
            }
        ],
        [
            {
                "type": "foreign_key",
                "columns": ["parent_id", "parent_id"],
                "target": "parent",
                "target_columns": ["id", "id"],
            }
        ],
        [{"type": "unique", "columns": ["parent_id"]}],
        {"type": "foreign_key"},
    ):
        try:
            normalize_object_metadata({**base, "declared_constraints": invalid})
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid constraint accepted: {invalid!r}")


def test_declared_composite_foreign_key_is_validated_as_composite(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE parent(region_id INTEGER, store_id INTEGER, PRIMARY KEY(region_id, store_id))"
        )
        conn.execute("INSERT INTO parent VALUES (1,10),(1,20)")
        conn.execute(
            "CREATE TABLE child(region_id INTEGER, store_id INTEGER, FOREIGN KEY(region_id, store_id) REFERENCES parent(region_id, store_id))"
        )
        conn.execute("INSERT INTO child VALUES (1,10),(1,20)")
        specs = [
            {"key": "child", "fqn": "main.child"},
            {"key": "parent", "fqn": "main.parent"},
        ]
        cfg = SemanticConfig(
            {
                "namespace": "fk_composite",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
            }
        )
        source = DuckDBSource(conn, specs)
        calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (calls.append(args), real(*args))[1]
        report = SemanticEngine(cfg, source=source).sync(publish=True, relations=True)
        item = next(r for r in report["relations"]["items"] if r["origin"] == "declared")
        assert item["source_keys"] == ["region_id", "store_id"], item
        assert item["target_keys"] == ["region_id", "store_id"], item
        assert item["verdict"] == "accepted" and item["served"] is True
        assert len(calls) == 1
    finally:
        conn.close()


def test_fk_outside_or_ambiguous_allowlist_reports_safe_diagnostic(tmp_path):
    # A referenced table outside the allowlist is not inspected or named in
    # diagnostics, and no relationship query is issued.
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE secret_target(id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE child(ref INTEGER REFERENCES secret_target(id))")
        conn.execute("INSERT INTO secret_target VALUES (1)")
        conn.execute("INSERT INTO child VALUES (1)")
        specs = [{"key": "child", "fqn": "main.child"}]
        cfg = SemanticConfig(
            {
                "namespace": "fk_unlisted",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path / "unlisted")},
            }
        )
        source = DuckDBSource(conn, specs)
        calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (calls.append(args), real(*args))[1]
        report = SemanticEngine(cfg, source=source).sync(publish=True, relations=True)
        assert report["constraint_diagnostics"] == [
            {"object": "child", "code": "constraint_target_not_allowlisted"}
        ], report
        assert "secret_target" not in repr(report)
        assert not calls
        active = Registry(LocalStorage(str(tmp_path / "unlisted")), cfg.namespace).load_active()
        assert set(active.objects) == {"child"}
    finally:
        conn.close()

    # Two allowlist keys resolving to the same referenced object are ambiguous:
    # fail closed and emit a code-only diagnostic.
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE child(ref INTEGER REFERENCES parent(id))")
        conn.execute("INSERT INTO parent VALUES (1)")
        conn.execute("INSERT INTO child VALUES (1)")
        specs = [
            {"key": "child", "fqn": "main.child"},
            {"key": "parent_a", "fqn": "main.parent"},
            {"key": "parent_b", "fqn": "main.parent"},
        ]
        cfg = SemanticConfig(
            {
                "namespace": "fk_ambiguous",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path / "ambiguous")},
            }
        )
        source = DuckDBSource(conn, specs)
        report = SemanticEngine(cfg, source=source).sync(relations=True)
        assert report["constraint_diagnostics"] == [
            {"object": "child", "code": "constraint_target_ambiguous_in_allowlist"}
        ], report
        assert not any(r["origin"] == "declared" for r in report["relations"]["items"])
        assert "parent" not in repr(report["constraint_diagnostics"])
    finally:
        conn.close()


def test_direct_describe_refreshes_only_the_objects_constraint_diagnostics():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE child(ref INTEGER REFERENCES parent(id))")
        conn.execute("CREATE TABLE other_parent(id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE other_child(ref INTEGER REFERENCES other_parent(id))")
        conn.execute("INSERT INTO parent VALUES (1)")
        conn.execute("INSERT INTO child VALUES (1)")
        conn.execute("INSERT INTO other_parent VALUES (2)")
        conn.execute("INSERT INTO other_child VALUES (2)")
        # Initially child has two aliases for its target and is diagnosed as
        # ambiguous; other_child independently remains outside the allowlist.
        source = DuckDBSource(
            conn,
            [
                {"key": "child", "fqn": "main.child"},
                {"key": "parent_a", "fqn": "main.parent"},
                {"key": "parent_b", "fqn": "main.parent"},
                {"key": "other_child", "fqn": "main.other_child"},
            ],
        )
        assert source.describe("child")["constraint_diagnostics"] == [
            "constraint_target_ambiguous_in_allowlist"
        ]
        assert source.describe("other_child")["constraint_diagnostics"] == [
            "constraint_target_not_allowlisted"
        ]

        # Resolve child by removing the duplicate alias, then describe it
        # directly (without describe_many). Its FK is now valid, and only its
        # previous diagnostic is cleared.
        del source._objects["parent_b"]
        refreshed = source.describe("child")
        assert refreshed["constraint_diagnostics"] == []
        assert refreshed["declared_constraints"] == [
            {
                "type": "foreign_key",
                "columns": ["ref"],
                "target": "parent_a",
                "target_columns": ["id"],
            }
        ]
        assert source._constraint_diagnostics["other_child"] == [
            "constraint_target_not_allowlisted"
        ]
        assert "child" not in source._constraint_diagnostics
    finally:
        conn.close()


def test_constraint_only_change_invalidates_d27_pair(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE child(parent_id INTEGER, alternate_id INTEGER)")
        conn.execute("INSERT INTO child VALUES (1,1)")
        conn.execute("CREATE TABLE parent(id INTEGER, alt_id INTEGER)")
        conn.execute("INSERT INTO parent VALUES (1,1)")
        specs = [
            {"key": "child", "fqn": "main.child"},
            {"key": "parent", "fqn": "main.parent"},
        ]
        cfg = SemanticConfig(
            {
                "namespace": "d27_constraint_only",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": str(tmp_path)},
            }
        )
        base = DuckDBSource(conn, specs)

        class MutableConstraintSource:
            use_alternate = False

            def __getattr__(self, name):
                return getattr(base, name)

            def describe_many(self, keys=None):
                result = base.describe_many(keys)
                result["child"]["declared_constraints"] = [
                    {
                        "type": "foreign_key",
                        "columns": ["parent_id"],
                        "target": "parent",
                        "target_columns": ["alt_id" if self.use_alternate else "id"],
                    }
                ]
                return result

        source = MutableConstraintSource()
        calls = []
        real = base.relationship_metrics
        base.relationship_metrics = lambda *args: (calls.append(args), real(*args))[1]
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source)
        first = engine.sync(publish=True, relations=True)
        assert first["relations"]["pairs_computed"] == 1 and len(calls) == 1
        calls.clear()
        source.use_alternate = True
        second = engine.sync(publish=True, relations=True)
        assert second["changed"].get("child") == ["declared_constraints"], second
        item = next(r for r in second["relations"]["items"] if r["origin"] == "declared")
        assert item["target_keys"] == ["alt_id"]
        assert second["relations"]["pairs_computed"] == 1
        assert second["relations"]["aggregate_queries"] == 1 and len(calls) == 1
    finally:
        conn.close()
