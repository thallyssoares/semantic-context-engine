"""Public regressions for Round 2 P0 catalog integrity findings."""

import duckdb
import threading

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.enrichment import DeterministicFakeLLM
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import LocalStorage
from semantic_context_engine.runtime import RuntimeView
from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.relations import validate_candidates
from semantic_context_engine.sources.duckdb import DuckDBSource
from semantic_context_engine.sources.fake import FakeSource


def _cfg(tmp_path, namespace, objects, source="duckdb"):
    return SemanticConfig(
        {
            "namespace": namespace,
            "source": {"type": source},
            "objects": objects,
            "storage": {"uri": str(tmp_path)},
        }
    )


def test_structural_only_sync_preserves_unaffected_semantics_and_invalidates_changed_pairs(
    tmp_path,
):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(store_id INTEGER, amount INTEGER)")
        conn.execute("INSERT INTO sales VALUES (1, 10)")
        conn.execute("CREATE TABLE stores(store_id INTEGER, region_id INTEGER)")
        conn.execute("INSERT INTO stores VALUES (1, 10)")
        conn.execute("CREATE TABLE regions(region_id INTEGER, region VARCHAR)")
        conn.execute("INSERT INTO regions VALUES (10, 'north')")
        objects = [
            {"key": "sales", "fqn": "main.sales"},
            {"key": "stores", "fqn": "main.stores"},
            {"key": "regions", "fqn": "main.regions"},
        ]
        cfg = _cfg(tmp_path, "partial", objects)
        source = DuckDBSource(conn, objects)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source, llm=DeterministicFakeLLM())
        assert engine.sync(publish=True, enrich=True, relations=True)["status"] == "published"
        old = registry.load_semantic()
        old_stores = old["entities"]["stores"]
        old_relationship = next(
            r for r in old["relationships"] if {r["source"], r["target"]} == {"sales", "stores"}
        )
        unaffected = next(
            r for r in old["relationships"] if {r["source"], r["target"]} == {"stores", "regions"}
        )

        conn.execute("ALTER TABLE sales ADD COLUMN note VARCHAR")
        report = engine.sync(publish=True)
        assert report["status"] == "published", report
        current = registry.load_semantic()
        assert current["entities"]["stores"] == old_stores
        assert "sales" not in current["entities"]
        assert current["semantic_pending"] == ["sales"]
        invalidated = next(r for r in current["relationships"] if r["id"] == old_relationship["id"])
        assert invalidated["verdict"] == "not_checked" and invalidated["served"] is False
        assert invalidated["metrics"] == {}
        preserved = next(r for r in current["relationships"] if r["id"] == unaffected["id"])
        assert preserved == unaffected
        assert len(current["relationship_cache"]) == 1
    finally:
        conn.close()


def test_unchanged_partial_modes_preserve_state_and_do_not_publish_or_recompute(
    tmp_path,
):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(store_id INTEGER, amount INTEGER)")
        conn.execute("INSERT INTO sales VALUES (1, 10)")
        conn.execute("CREATE TABLE stores(store_id INTEGER)")
        conn.execute("INSERT INTO stores VALUES (1)")
        objects = [
            {"key": "sales", "fqn": "main.sales"},
            {"key": "stores", "fqn": "main.stores"},
        ]
        cfg = _cfg(tmp_path, "partial_modes", objects)
        source = DuckDBSource(conn, objects)
        llm = DeterministicFakeLLM()
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source, llm=llm)
        assert engine.sync(publish=True, enrich=True, relations=True)["status"] == "published"
        original_version = registry.load_active().version
        original = registry.load_semantic(original_version)
        query_calls = []
        real = source.relationship_metrics
        source.relationship_metrics = lambda *args: (
            query_calls.append(args),
            real(*args),
        )[1]
        for flags in (
            {},
            {"enrich": True},
            {"relations": True},
            {"enrich": True, "relations": True},
        ):
            llm.calls.clear()
            report = engine.sync(publish=True, **flags)
            assert report["status"] == "no_changes", report
            assert registry.load_active().version == original_version
            assert registry.load_semantic() == original
            assert not query_calls and not llm.calls
    finally:
        conn.close()


def test_compilation_cas_uses_captured_baseline_not_latest_pointer(tmp_path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE item(id INTEGER)")
        conn.execute("INSERT INTO item VALUES (1)")
        objects = [{"key": "item", "fqn": "main.item"}]
        cfg = _cfg(tmp_path, "cas", objects)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        source = DuckDBSource(conn, objects)
        engine = SemanticEngine(cfg, registry=registry, source=source)
        assert engine.sync(publish=True)["status"] == "published"
        baseline = registry.read_active_pointer()
        assert baseline and baseline["version"] == registry.load_active().version

        # Pause the compiler after its baseline read, then publish from another
        # engine before allowing the stale compiler to finish.
        entered, resume = threading.Event(), threading.Event()

        class BlockingSource(DuckDBSource):
            block = False

            def describe_many(self, keys=None):
                if self.block:
                    entered.set()
                    assert resume.wait(5)
                return super().describe_many(keys)

        blocking = BlockingSource(conn, objects)
        stale_engine = SemanticEngine(cfg, registry=registry, source=blocking)
        blocking.block = True
        result = {}
        worker = threading.Thread(target=lambda: result.update(stale_engine.sync(publish=True)))
        worker.start()
        assert entered.wait(5)
        conn.execute("ALTER TABLE item ADD COLUMN label VARCHAR")
        newer = engine.sync(publish=True)
        assert newer["status"] == "published", newer
        candidate = registry.load_active()
        resume.set()
        worker.join(5)
        assert not worker.is_alive()
        stale = result
        assert stale["status"] == "failed", stale
        assert "Concurrent publication conflict" in stale["failed"]["publish"]
        assert stale["compiled_against"] == baseline["version"]
        assert stale["active_at_failure"] == candidate.version
        assert registry.load_active().version == candidate.version
    finally:
        conn.close()


def test_override_revision_change_during_compile_aborts_without_losing_human_edit(
    tmp_path,
):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE item(id INTEGER)")
        conn.execute("INSERT INTO item VALUES (1)")
        objects = [{"key": "item", "fqn": "main.item"}]
        cfg = _cfg(tmp_path, "override_race", objects)
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        source = DuckDBSource(conn, objects)
        engine = SemanticEngine(cfg, registry=registry, source=source)
        assert engine.sync(publish=True)["status"] == "published"
        old_pointer = registry.read_active_pointer()
        conn.execute("ALTER TABLE item ADD COLUMN note VARCHAR")

        entered, resume = threading.Event(), threading.Event()

        class PausedSource(DuckDBSource):
            def describe_many(self, keys):
                entered.set()
                assert resume.wait(timeout=5)
                return super().describe_many(keys)

        engine.source = PausedSource(conn, objects)
        outcome = {}
        worker = threading.Thread(target=lambda: outcome.update(engine.sync(publish=True)))
        worker.start()
        assert entered.wait(timeout=5)
        human_edit = {
            "schema_version": 1,
            "relationships": [],
            "objects": {"item": {"role": "human-reviewed"}},
        }
        registry.save_overrides(human_edit)
        resume.set()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert outcome["status"] == "failed" and "Overrides changed" in str(outcome["failed"]), (
            outcome
        )
        assert registry.read_active_pointer() == old_pointer
        assert registry.load_overrides() == human_edit
    finally:
        conn.close()


def test_report_artifact_failure_keeps_old_pointer_and_orphan_cannot_be_activated(
    tmp_path,
):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE item(id INTEGER)")
        conn.execute("INSERT INTO item VALUES (1)")
        objects = [{"key": "item", "fqn": "main.item"}]
        cfg = _cfg(tmp_path, "artifact_failure", objects)

        class FailingStorage(LocalStorage):
            fail_report = False

            def write_json_exclusive(self, filename, data):
                if self.fail_report and filename.endswith("report.json"):
                    raise OSError("injected report write failure")
                return super().write_json_exclusive(filename, data)

        storage = FailingStorage(str(tmp_path))
        registry = Registry(storage, cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=DuckDBSource(conn, objects))
        first = engine.sync(publish=True)
        assert first["status"] == "published"
        previous = registry.load_active().version
        persisted_report = registry.storage.read_json(
            f"{cfg.namespace}/snapshots/{previous}/report.json"
        )
        assert persisted_report["publication_state"] == "prepared"
        assert persisted_report["candidate"] == previous
        assert persisted_report["status"] == "candidate_ready"
        conn.execute("ALTER TABLE item ADD COLUMN value INTEGER")
        storage.fail_report = True
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert report["failed"]["publish"] == "storage_unavailable"
        assert registry.load_active().version == previous
        candidate = report["candidate"]
        assert registry.load_snapshot(candidate) is not None
        try:
            registry.activate_version(candidate)
        except ValueError as exc:
            assert "incomplete" in str(exc)
        else:
            raise AssertionError("snapshot without report must not be activatable")
    finally:
        conn.close()


def test_custom_source_cannot_substitute_physical_object_for_authorized_fqn(tmp_path):
    objects = [{"key": "sales", "fqn": "APPROVED.GOLD.SALES"}]
    cfg = _cfg(tmp_path, "physical_identity", objects, source="custom")

    class SubstitutingSource(FakeSource):
        def allowlist(self):
            return ("sales",)

        def all_fqns(self):
            return ("UNAUTHORIZED.SECRET.TABLE",)

        def describe(self, key):
            raw = FakeSource().describe("vendas_diarias")
            return {**raw, "key": key, "fqn": "UNAUTHORIZED.SECRET.TABLE"}

    registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
    report = SemanticEngine(cfg, registry=registry, source=SubstitutingSource()).sync(publish=True)
    assert report["status"] == "failed", report
    assert "physical identity" in str(report["failed"]).lower(), report
    assert registry.load_active() is None


def test_relationship_metrics_report_directional_fanout_when_unmatched_rows_hide_expansion():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE left_side(k INTEGER)")
        conn.execute("INSERT INTO left_side SELECT * FROM range(1, 101)")
        conn.execute("CREATE TABLE right_side(k INTEGER)")
        conn.execute("INSERT INTO right_side VALUES (1), (1)")
        specs = [
            {"key": "left", "fqn": "main.left_side"},
            {"key": "right", "fqn": "main.right_side"},
        ]
        source = DuckDBSource(conn, specs)
        from semantic_context_engine.normalization import normalize_object_metadata

        left = normalize_object_metadata(source.describe("left"))
        right = normalize_object_metadata(source.describe("right"))
        metrics = source.relationship_metrics(left, right, ["k"], ["k"])
        assert metrics["cardinality"] == "1:N", metrics
        assert metrics["fanout"] == 0.02, metrics  # legacy whole-input ratio
        assert metrics["source_fanout"] == 2.0, metrics
        assert metrics["target_fanout"] == 1.0, metrics
        reverse = source.relationship_metrics(right, left, ["k"], ["k"])
        assert reverse["cardinality"] == "N:1", reverse
        assert reverse["source_fanout"] == 1.0 and reverse["target_fanout"] == 2.0, reverse
        from semantic_context_engine.relations import validate_candidates

        reverse_result = validate_candidates(
            source,
            {"right": right, "left": left},
            [
                {
                    "source": "left",
                    "target": "right",
                    "source_keys": ["k"],
                    "target_keys": ["k"],
                    "type": "join",
                    "origin": "deterministic",
                }
            ],
            min_match_rate=0,
            query_budget_per_pair=1,
        )[0]
        assert reverse_result["verdict"] == "warning_one_to_many", reverse_result
        assert reverse_result["metrics"]["cardinality"] == "1:N"
        assert reverse_result["served"] is True and "multiply" in reverse_result["caution"]
        assert (
            "1:N" in reverse_result["caution"] and "many-to-many" not in reverse_result["caution"]
        )
    finally:
        conn.close()


def test_null_only_keys_are_unmatched_and_numeric_normalization_preserves_decimals():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE left_side(k DOUBLE)")
        conn.execute("INSERT INTO left_side VALUES (NULL), (1.2), (12.0)")
        conn.execute("CREATE TABLE right_side(k DOUBLE)")
        conn.execute("INSERT INTO right_side VALUES (NULL), (1.2)")
        specs = [
            {"key": "left", "fqn": "main.left_side"},
            {"key": "right", "fqn": "main.right_side"},
        ]
        source = DuckDBSource(conn, specs)
        from semantic_context_engine.normalization import normalize_object_metadata

        left = normalize_object_metadata(source.describe("left"))
        right = normalize_object_metadata(source.describe("right"))
        metrics = source.relationship_metrics(left, right, ["k"], ["k"])
        assert metrics["source_null_key_rows"] == 1 and metrics["target_null_key_rows"] == 1
        assert metrics["source_match_rate"] == 1 / 3 and metrics["target_match_rate"] == 1 / 2
        assert metrics["source_fanout"] == 1 and metrics["cardinality"] == "1:1"
        conn.execute("DELETE FROM left_side")
        conn.execute("INSERT INTO left_side VALUES (NULL)")
        conn.execute("DELETE FROM right_side")
        conn.execute("INSERT INTO right_side VALUES (NULL)")
        nulls = source.relationship_metrics(left, right, ["k"], ["k"])
        assert nulls["matched_keys"] == 0 and nulls["source_match_rate"] == 0
        assert nulls["fanout"] == 0 and nulls["cardinality"] == "unknown"
        conn.execute("CREATE TABLE text_left(k VARCHAR)")
        conn.execute("INSERT INTO text_left VALUES ('---'), ('abc')")
        conn.execute("CREATE TABLE text_right(k VARCHAR)")
        conn.execute("INSERT INTO text_right VALUES ('!!!'), ('ABC')")
        text_specs = [
            {"key": "text_left", "fqn": "main.text_left"},
            {"key": "text_right", "fqn": "main.text_right"},
        ]
        text_source = DuckDBSource(conn, text_specs)
        text_left = normalize_object_metadata(text_source.describe("text_left"))
        text_right = normalize_object_metadata(text_source.describe("text_right"))
        empty = text_source.relationship_metrics(text_left, text_right, ["k"], ["k"])
        assert empty["source_empty_key_rows"] == 1 and empty["target_empty_key_rows"] == 1
        assert empty["source_null_key_rows"] == 0 and empty["target_null_key_rows"] == 0
        assert empty["matched_keys"] == 1 and empty["source_match_rate"] == 0.5
    finally:
        conn.close()


def test_cardinality_matrix_is_directional_with_unmatched_and_null_keys():
    """Cardinality describes key multiplicity; direction controls fanout."""
    import duckdb

    from semantic_context_engine.sources.duckdb import DuckDBSource

    conn = duckdb.connect(":memory:")
    try:
        cases = {
            "1:1": ([(1,), (2,), (None,), (9,)], [(1,), (2,), (None,)]),
            "N:1": ([(1,), (1,), (2,), (None,)], [(1,), (2,), (3,), (None,)]),
            "1:N": ([(1,), (2,), (3,), (None,)], [(1,), (1,), (2,), (None,)]),
            "N:N": ([(1,), (1,), (2,), (None,)], [(1,), (1,), (2,), (None,)]),
        }
        for index, (expected, (left_rows, right_rows)) in enumerate(cases.items()):
            left_table, right_table = f"l{index}", f"r{index}"
            conn.execute(f"CREATE TABLE {left_table}(k INTEGER)")
            conn.execute(f"CREATE TABLE {right_table}(k INTEGER)")
            conn.executemany(f"INSERT INTO {left_table} VALUES (?)", left_rows)
            conn.executemany(f"INSERT INTO {right_table} VALUES (?)", right_rows)
            specs = [
                {"key": "left", "fqn": f"main.{left_table}"},
                {"key": "right", "fqn": f"main.{right_table}"},
            ]
            source = DuckDBSource(conn, specs)
            left = normalize_object_metadata(source.describe("left"))
            right = normalize_object_metadata(source.describe("right"))
            forward = source.relationship_metrics(left, right, ["k"], ["k"])
            reverse = source.relationship_metrics(right, left, ["k"], ["k"])
            assert forward["cardinality"] == expected, forward
            assert reverse["cardinality"] == (
                "N:1" if expected == "1:N" else "1:N" if expected == "N:1" else expected
            ), reverse
            assert forward["source_null_key_rows"] == forward["target_null_key_rows"] == 1
            assert forward["source_match_rate"] < 1 and forward["target_match_rate"] < 1
            assert forward["source_fanout"] == reverse["target_fanout"]
            assert forward["target_fanout"] == reverse["source_fanout"]
    finally:
        conn.close()


def test_time_only_candidates_are_skipped_but_entity_plus_time_is_validated():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE temporal_a(id INTEGER, day DATE, hour TIME)")
        conn.execute(
            "INSERT INTO temporal_a VALUES (1, '2026-01-01', '09:00'), (2, '2026-01-02', '10:00')"
        )
        conn.execute("CREATE TABLE temporal_b(id INTEGER, day DATE, hour TIME)")
        conn.execute(
            "INSERT INTO temporal_b VALUES (1, '2026-01-01', '09:00'), (2, '2026-01-02', '10:00')"
        )
        specs = [{"key": key, "fqn": f"main.temporal_{key}"} for key in ("a", "b")]
        source = DuckDBSource(conn, specs)
        objects = {key: normalize_object_metadata(source.describe(key)) for key in ("a", "b")}
        time_only = {
            "source": "a",
            "target": "b",
            "source_keys": ["day", "hour"],
            "target_keys": ["day", "hour"],
            "type": "temporal",
            "origin": "llm",
        }
        composite = {**time_only, "source_keys": ["id", "day"], "target_keys": ["id", "day"]}
        skipped = validate_candidates(
            source, objects, [time_only], min_match_rate=0, query_budget_per_pair=1
        )[0]
        checked = validate_candidates(
            source, objects, [composite], min_match_rate=0, query_budget_per_pair=1
        )[0]
        assert skipped["verdict"] == "not_checked" and not skipped["metrics"]
        assert checked["metrics"]["cardinality"] == "1:1" and checked["verdict"] == "accepted"
    finally:
        conn.close()


def test_invalid_or_nonfinite_source_metrics_never_mark_a_relationship_served():
    from semantic_context_engine.models import ColumnMeta, ObjectSnapshot
    from semantic_context_engine.relations import validate_candidates

    objects = {
        "a": ObjectSnapshot("a", "main.a", "TABLE", columns={"id": ColumnMeta("id", "INTEGER")}),
        "b": ObjectSnapshot("b", "main.b", "TABLE", columns={"id": ColumnMeta("id", "INTEGER")}),
    }

    class BadMetricsSource:
        calls = 0

        @property
        def capabilities(self):
            from semantic_context_engine.sources.base import SourceCapabilities

            return SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, *args):
            self.calls += 1
            return {
                "source_match_rate": 2.0,
                "target_match_rate": float("nan"),
                "fanout": -1,
                "source_fanout": 1,
                "target_fanout": 1,
                "cardinality": "N:N",
            }

    source = BadMetricsSource()
    result = validate_candidates(
        source,
        objects,
        [
            {
                "source": "a",
                "target": "b",
                "source_keys": ["id"],
                "target_keys": ["id"],
                "type": "join",
                "origin": "deterministic",
            },
            {
                "source": "a",
                "target": "a",
                "source_keys": ["id"],
                "target_keys": ["id"],
                "type": "join",
                "origin": "llm",
            },
        ],
        min_match_rate=0.5,
        query_budget_per_pair=1,
    )[0]
    assert result["verdict"] == "not_checked" and result["served"] is False, result
    assert result["metrics"] == {}
    results = validate_candidates(
        source,
        objects,
        [
            {
                "source": "a",
                "target": "a",
                "source_keys": ["id"],
                "target_keys": ["id"],
                "type": "join",
                "origin": "llm",
            }
        ],
        min_match_rate=0.5,
        query_budget_per_pair=1,
    )
    assert results[0]["verdict"] == "not_checked" and source.calls == 1


def test_runtime_keeps_distinct_human_relationships_and_never_serves_unchecked_declaration(
    tmp_path,
):
    cfg = _cfg(
        tmp_path,
        "human_rel",
        [
            {"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"},
            {"key": "lojas", "fqn": "DEMO.GOLD.VW_LOJAS"},
        ],
        source="fake",
    )
    registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=FakeSource(), llm=DeterministicFakeLLM())
    assert engine.sync(publish=True, enrich=True, relations=True)["status"] == "published"
    semantic = registry.load_semantic()
    semantic["relationships"] = [
        {
            "id": "generated",
            "type": "join",
            "source": "vendas_diarias",
            "target": "lojas",
            "source_keys": ["LOJA_ID"],
            "target_keys": ["LOJA_ID"],
            "verdict": "accepted",
            "metrics": {"cardinality": "N:1", "fanout": 1.0},
            "served": True,
        }
    ]
    registry.storage.write_json(
        f"{cfg.namespace}/snapshots/{registry.load_active().version}/semantic.json",
        semantic,
    )
    registry.save_overrides(
        {
            "schema_version": 1,
            "relationships": [
                {
                    "id": "declared-a",
                    "type": "join",
                    "source": "vendas_diarias",
                    "target": "lojas",
                    "source_columns": ["LOJA_ID"],
                    "target_columns": ["LOJA_ID"],
                    "reason": "declared",
                },
                {
                    "id": "declared-b",
                    "type": "join",
                    "source": "lojas",
                    "target": "vendas_diarias",
                    "source_columns": ["LOJA_ID"],
                    "target_columns": ["LOJA_ID"],
                    "reason": "another declaration",
                },
            ],
        }
    )
    view = RuntimeView(registry.storage, cfg.namespace, ttl_seconds=0)
    details = view.detail(["vendas_diarias", "lojas"])
    assert len(details["cruzamentos_entre_eles"]) == 2, details
    assert {r["id"] for r in details["cruzamentos_entre_eles"]} == {
        "declared-a",
        "declared-b",
    }
    assert all(
        r["servida"] is False and r["veredito"] == "not_checked"
        for r in details["cruzamentos_entre_eles"]
    )


def test_normalized_column_collisions_do_not_create_arbitrary_relationships():
    from semantic_context_engine.models import ColumnMeta, ObjectSnapshot
    from semantic_context_engine.relations import deterministic_candidates

    objects = {
        "a": ObjectSnapshot(
            "a",
            "main.a",
            "TABLE",
            columns={
                "user_id": ColumnMeta("user_id", "INTEGER"),
                "USER-ID": ColumnMeta("USER-ID", "INTEGER"),
                "event_day": ColumnMeta("event_day", "DATE"),
            },
        ),
        "b": ObjectSnapshot(
            "b",
            "main.b",
            "TABLE",
            columns={
                "userid": ColumnMeta("userid", "INTEGER"),
                "event_day": ColumnMeta("event_day", "DATE"),
            },
        ),
    }
    candidates = deterministic_candidates(objects)
    # user_id and USER-ID normalize to the same token; inference must not
    # choose either by iteration order. Temporal-only pairs are not proposed.
    assert not any(
        "user_id" in c["source_keys"] or "USER-ID" in c["source_keys"] for c in candidates
    )
    assert candidates == []


def test_lossy_text_value_normalization_collision_blocks_relationship_serving():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE left_text(k VARCHAR)")
        conn.execute("INSERT INTO left_text VALUES ('A-B'), ('AB')")
        conn.execute("CREATE TABLE right_text(k VARCHAR)")
        conn.execute("INSERT INTO right_text VALUES ('AB')")
        specs = [
            {"key": "left", "fqn": "main.left_text"},
            {"key": "right", "fqn": "main.right_text"},
        ]
        source = DuckDBSource(conn, specs)
        objects = {
            key: normalize_object_metadata(source.describe(key)) for key in ("left", "right")
        }
        metrics = source.relationship_metrics(objects["left"], objects["right"], ["k"], ["k"])
        assert metrics["normalization_collision"] is True, metrics
        row = validate_candidates(
            source,
            objects,
            [
                {
                    "source": "left",
                    "target": "right",
                    "source_keys": ["k"],
                    "target_keys": ["k"],
                    "type": "join",
                    "origin": "deterministic",
                }
            ],
            min_match_rate=0,
            query_budget_per_pair=1,
        )[0]
        assert row["verdict"] == "not_checked" and row["served"] is False, row
    finally:
        conn.close()


def test_match_threshold_is_strict_at_equal_boundary_and_multiple_relations_survive():
    from semantic_context_engine.models import ColumnMeta, ObjectSnapshot

    objects = {
        key: ObjectSnapshot(
            key,
            f"main.{key}",
            "TABLE",
            columns={
                "id": ColumnMeta("id", "INTEGER"),
                "account_id": ColumnMeta("account_id", "INTEGER"),
            },
        )
        for key in ("a", "b")
    }

    class MetricsSource:
        capabilities = __import__(
            "semantic_context_engine.sources.base", fromlist=["SourceCapabilities"]
        ).SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, _left, _right, source_keys, _target_keys):
            # Distinct valid mappings on the same object pair are separate
            # candidates. Both rates equal the configured threshold exactly.
            rate = 0.75 if source_keys == ["id"] else 0.9
            return {
                "source_match_rate": rate,
                "target_match_rate": rate,
                "fanout": 1.0,
                "source_fanout": 1.0,
                "target_fanout": 1.0,
                "cardinality": "1:1",
                "normalization_collision": False,
            }

    candidates = [
        {
            "source": "a",
            "target": "b",
            "source_keys": [col],
            "target_keys": [col],
            "type": "join",
            "origin": "deterministic",
        }
        for col in ("id", "account_id")
    ]
    rows = validate_candidates(
        MetricsSource(), objects, candidates, min_match_rate=0.75, query_budget_per_pair=2
    )
    assert len(rows) == 2
    assert [row["verdict"] for row in rows] == ["below_threshold", "accepted"]
    assert all(row["served"] is (row["verdict"] == "accepted") for row in rows)


def test_conflicted_forbidden_override_suppresses_generated_relationship_safely(tmp_path):
    cfg = _cfg(
        tmp_path,
        "forbidden_conflict",
        [
            {"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"},
            {"key": "lojas", "fqn": "DEMO.GOLD.VW_LOJAS"},
        ],
        source="fake",
    )
    registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=FakeSource(), llm=DeterministicFakeLLM())
    assert engine.sync(publish=True, enrich=True, relations=True)["status"] == "published"
    semantic = registry.load_semantic()
    semantic["relationships"] = [
        {
            "id": "generated-approved",
            "type": "join",
            "source": "vendas_diarias",
            "target": "lojas",
            "source_keys": ["LOJA_ID"],
            "target_keys": ["LOJA_ID"],
            "verdict": "accepted",
            "metrics": {"cardinality": "N:1"},
            "served": True,
        }
    ]
    registry.storage.write_json(
        f"{cfg.namespace}/snapshots/{registry.load_active().version}/semantic.json", semantic
    )
    registry.save_overrides(
        {
            "schema_version": 1,
            "relationships": [
                {
                    "id": "human-forbidden",
                    "type": "forbidden",
                    "source": "vendas_diarias",
                    "target": "lojas",
                    "source_columns": ["removed_column"],
                    "target_columns": ["LOJA_ID"],
                    "reason": "review required",
                }
            ],
        }
    )
    result = RuntimeView(registry.storage, cfg.namespace, ttl_seconds=0).detail(
        ["vendas_diarias", "lojas"]
    )
    rows = result["cruzamentos_entre_eles"]
    assert len(rows) == 1 and rows[0]["id"] == "human-forbidden", result
    assert rows[0]["veredito"] == "forbidden" and rows[0]["servida"] is False
    assert result["override_conflicts"]
    assert "generated-approved" not in repr(result)
