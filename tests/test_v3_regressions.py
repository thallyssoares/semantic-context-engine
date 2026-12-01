"""Focused regressions for the V3-01 relation ledger and V3-02 no_changes CAS."""

from semantic_context_engine.models import ColumnMeta, ObjectSnapshot, StructuralSnapshot
from semantic_context_engine.registry import Registry
from types import SimpleNamespace
from threading import Event, Thread
import multiprocessing
import hashlib
import json
import time

from semantic_context_engine.pipeline import RelationPipeline
from semantic_context_engine.domain_contracts import SemanticArtifactContract
from semantic_context_engine.relations import candidate_identity
from semantic_context_engine.enrichment import _generate
from semantic_context_engine.storage import MemoryStorage
from semantic_context_engine.storage import LocalStorage
from semantic_context_engine.sources.base import SourceCapabilities
from semantic_context_engine.sources.duckdb import DuckDBSource
from semantic_context_engine.hierarchies import infer_hierarchies
from semantic_context_engine.relations import validate_candidates
from semantic_context_engine.errors import (
    AggregateQueryBudgetExceeded,
    AggregateQueryExecutionError,
)


def _two_candidate_fixture():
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
        for key in ("left", "right")
    }
    candidates = [
        {
            "source": "left",
            "target": "right",
            "source_keys": [column],
            "target_keys": [column],
            "type": "join",
            "origin": "deterministic",
        }
        for column in ("id", "account_id")
    ]
    return objects, candidates


def test_v301_pipeline_resumes_candidates_without_breaking_validator_api():
    objects, candidates = _two_candidate_fixture()

    class FlakySource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def __init__(self):
            self.calls = []
            self.fail_once = False

        def relationship_metrics(self, _left, _right, source_keys, _target_keys):
            key = tuple(source_keys)
            self.calls.append(key)
            if self.fail_once:
                self.fail_once = False
                raise RuntimeError("temporary aggregate failure")
            return {
                "source_match_rate": 1.0,
                "target_match_rate": 1.0,
                "fanout": 1.0,
                "source_fanout": 1.0,
                "target_fanout": 1.0,
                "cardinality": "1:1",
                "normalization_collision": False,
            }

    source = FlakySource()
    # The public validator remains list-returning. Per-pair scheduling and
    # durable work state belong to SemanticPipeline, which has incremental IO.
    direct = validate_candidates(
        source, objects, candidates, min_match_rate=0, query_budget_per_pair=1
    )
    assert isinstance(direct, list) and len(direct) == 2

    left = objects["left"]
    left.declared_constraints = [
        {
            "type": "foreign_key",
            "target": "right",
            "columns": ["id"],
            "target_columns": ["account_id"],
        },
        {
            "type": "foreign_key",
            "target": "right",
            "columns": ["account_id"],
            "target_columns": ["id"],
        },
    ]
    source.calls.clear()
    source.fail_once = False
    storage_registry = Registry(MemoryStorage(), "candidate_resume")
    config = SimpleNamespace(
        relation_min_match_rate=0,
        relation_query_budget_per_pair=1,
        relation_max_pairs=10,
    )
    pipeline = RelationPipeline(config=config, source=source, llm=None)
    initial = StructuralSnapshot("v1", objects=objects)
    report = {"status": "published", "added": list(objects), "changed": {}, "removed": []}

    first = pipeline.process(
        storage_registry,
        None,
        initial,
        dict(report),
        objects,
        {"schema_version": 1, "entities": {}},
        relations=True,
        recompute_relations=False,
    )
    first_data = first["semantic_data"]
    assert len(source.calls) == 1, (source.calls, first["report"], first_data)
    assert sorted(work["state"] for work in first_data["relationship_work"].values()) == [
        "completed",
        "pending",
        "pending",
    ]
    storage_registry.save_active(initial, published=True, semantic_data=first_data)

    source.fail_once = True
    baseline = storage_registry.load_active()
    second_snapshot = StructuralSnapshot("v2", objects=objects)
    second = pipeline.process(
        storage_registry,
        baseline,
        second_snapshot,
        {"status": "no_changes", "added": [], "changed": {}, "removed": []},
        objects,
        None,
        relations=True,
        recompute_relations=False,
    )
    second_data = second["semantic_data"]
    assert len(source.calls) == 2, "completed candidate is reused; pending candidate retried"
    assert sorted(work["state"] for work in second_data["relationship_work"].values()) == [
        "completed",
        "pending",
        "retryable",
    ]
    assert sum(bool(item.get("served")) for item in second_data["relationships"]) == 1

    storage_registry.save_active(
        second_snapshot,
        published=True,
        expected_pointer=storage_registry.read_active_pointer(),
        semantic_data=second_data,
    )
    baseline = storage_registry.load_active()
    third_snapshot = StructuralSnapshot("v3", objects=objects)
    third = pipeline.process(
        storage_registry,
        baseline,
        third_snapshot,
        {"status": "no_changes", "added": [], "changed": {}, "removed": []},
        objects,
        None,
        relations=True,
        recompute_relations=False,
    )
    assert len(source.calls) == 3, "fresh pending candidate progresses before a retry"
    assert sorted(
        work["state"] for work in third["semantic_data"]["relationship_work"].values()
    ) == [
        "completed",
        "completed",
        "retryable",
    ]
    storage_registry.save_active(
        third_snapshot,
        published=True,
        expected_pointer=storage_registry.read_active_pointer(),
        semantic_data=third["semantic_data"],
    )
    baseline = storage_registry.load_active()
    fourth = pipeline.process(
        storage_registry,
        baseline,
        StructuralSnapshot("v4", objects=objects),
        {"status": "no_changes", "added": [], "changed": {}, "removed": []},
        objects,
        None,
        relations=True,
        recompute_relations=False,
    )
    assert len(source.calls) == 4, "the transient failure retries after pending work is drained"
    assert all(
        work["state"] == "completed"
        for work in fourth["semantic_data"]["relationship_work"].values()
    )


def test_v301_budget_counts_statements_from_multi_statement_adapter():
    import duckdb

    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE aggregate_fixture(value INTEGER)")
    connection.execute("INSERT INTO aggregate_fixture VALUES (1),(2)")
    objects, _ = _two_candidate_fixture()
    objects["left"].declared_constraints = [
        {
            "type": "foreign_key",
            "target": "right",
            "columns": ["id"],
            "target_columns": ["account_id"],
        }
    ]

    class MultiStatementSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def __init__(self):
            self.adapter_calls = 0
            self.aggregate_statements = 0
            self.budgets = []

        def relationship_metrics(self, *_args, **_kwargs):
            raise AssertionError("metered adapters must use relationship_metrics_counted")

        def relationship_metrics_counted(
            self,
            *_args,
            max_aggregate_queries,
            **_kwargs,
        ):
            self.adapter_calls += 1
            self.budgets.append(max_aggregate_queries)
            statement_cost = 2
            if max_aggregate_queries < statement_cost:
                raise AggregateQueryBudgetExceeded("two statements required")
            for _ in range(statement_cost):
                connection.execute("SELECT COUNT(*) FROM aggregate_fixture").fetchone()
                self.aggregate_statements += 1
            return (
                {
                    "source_match_rate": 1.0,
                    "target_match_rate": 1.0,
                    "fanout": 1.0,
                    "source_fanout": 1.0,
                    "target_fanout": 1.0,
                    "cardinality": "1:1",
                    "normalization_collision": False,
                },
                statement_cost,
            )

    source = MultiStatementSource()
    registry = Registry(MemoryStorage(), "count_statement_budget")
    pipeline = RelationPipeline(
        config=SimpleNamespace(
            relation_min_match_rate=0,
            relation_query_budget_per_pair=2,
            relation_max_pairs=10,
        ),
        source=source,
        llm=None,
    )
    snapshot = StructuralSnapshot("v1", objects=objects)
    result = pipeline.process(
        registry,
        None,
        snapshot,
        {"status": "published", "added": list(objects), "changed": {}, "removed": []},
        objects,
        {"schema_version": 1, "entities": {}},
        relations=True,
        recompute_relations=False,
    )

    assert source.adapter_calls == 1
    assert source.aggregate_statements == 2
    assert source.budgets == [2]
    assert result["report"]["relations"]["aggregate_queries"] == 2
    assert (
        sum(
            work["state"] == "completed"
            for work in result["semantic_data"]["relationship_work"].values()
        )
        == 1
    )
    assert any(
        work["state"] == "pending" for work in result["semantic_data"]["relationship_work"].values()
    )

    constrained_source = MultiStatementSource()
    constrained_pipeline = RelationPipeline(
        config=SimpleNamespace(
            relation_min_match_rate=0,
            relation_query_budget_per_pair=1,
            relation_max_pairs=10,
        ),
        source=constrained_source,
        llm=None,
    )
    constrained = constrained_pipeline.process(
        Registry(MemoryStorage(), "insufficient_statement_budget"),
        None,
        StructuralSnapshot("v1", objects=objects),
        {"status": "published", "added": list(objects), "changed": {}, "removed": []},
        objects,
        {"schema_version": 1, "entities": {}},
        relations=True,
        recompute_relations=False,
    )
    assert constrained_source.aggregate_statements == 0
    assert constrained["report"]["relations"]["aggregate_queries"] == 0
    assert all(
        work["state"] == "retryable"
        for work in constrained["semantic_data"]["relationship_work"].values()
    )
    connection.close()


def test_v301_direct_validator_enforces_budget_per_pair_and_counts_adapter_statements():
    objects, candidates = _two_candidate_fixture()

    class CountedSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def __init__(self):
            self.executed = 0
            self.calls = 0

        def relationship_metrics(self, *_args, **_kwargs):
            raise AssertionError("counted adapter should be selected")

        def relationship_metrics_counted(self, *_args, max_aggregate_queries, **_kwargs):
            self.calls += 1
            cost = 1
            if max_aggregate_queries < cost:
                raise AggregateQueryBudgetExceeded("budget exhausted before execution")
            self.executed += cost
            return (
                {
                    "source_match_rate": 1.0,
                    "target_match_rate": 1.0,
                    "fanout": 1.0,
                    "source_fanout": 1.0,
                    "target_fanout": 1.0,
                    "cardinality": "1:1",
                    "normalization_collision": False,
                },
                cost,
            )

    source = CountedSource()
    result = validate_candidates(
        source, objects, candidates, min_match_rate=0, query_budget_per_pair=1
    )
    assert isinstance(result, list) and len(result) == len(candidates)
    assert source.calls == source.executed == 1
    assert [item["verdict"] for item in result].count("accepted") == 1
    assert [item["caution"] for item in result].count("aggregate_query_budget_exhausted") == 1


def test_v301_metered_transient_failure_charges_known_executed_statements():
    objects, _ = _two_candidate_fixture()
    objects["left"].declared_constraints = [
        {
            "type": "foreign_key",
            "target": "right",
            "columns": ["id"],
            "target_columns": ["account_id"],
        },
        {
            "type": "foreign_key",
            "target": "right",
            "columns": ["account_id"],
            "target_columns": ["id"],
        },
    ]

    class FailingMeteredSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def __init__(self):
            self.calls = 0
            self.executed = 0

        def relationship_metrics(self, *_args, **_kwargs):
            raise AssertionError("metered source must use the counted extension")

        def relationship_metrics_counted(self, *_args, max_aggregate_queries, **_kwargs):
            self.calls += 1
            assert max_aggregate_queries == 1
            self.executed += 1
            raise AggregateQueryExecutionError(executed_count=1)

    source = FailingMeteredSource()
    result = RelationPipeline(
        config=SimpleNamespace(
            relation_min_match_rate=0,
            relation_query_budget_per_pair=1,
            relation_max_pairs=10,
        ),
        source=source,
        llm=None,
    ).process(
        Registry(MemoryStorage(), "metered_failure_count"),
        None,
        StructuralSnapshot("v1", objects=objects),
        {"status": "published", "added": list(objects), "changed": {}, "removed": []},
        objects,
        {"schema_version": 1, "entities": {}},
        relations=True,
        recompute_relations=False,
    )

    assert source.calls == source.executed == 1
    assert result["report"]["relations"]["aggregate_queries"] == 1
    assert result["report"]["relations"]["aggregate_query_count_unknown"] is False
    states = [work["state"] for work in result["semantic_data"]["relationship_work"].values()]
    assert states.count("retryable") == 1
    assert states.count("pending") >= 1


def test_v301_unmetered_transient_failure_reserves_budget_and_marks_count_unknown():
    objects, _ = _two_candidate_fixture()
    objects["left"].declared_constraints = [
        {
            "type": "foreign_key",
            "target": "right",
            "columns": ["id"],
            "target_columns": ["account_id"],
        },
        {
            "type": "foreign_key",
            "target": "right",
            "columns": ["account_id"],
            "target_columns": ["id"],
        },
    ]

    class UnmeteredFailingSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def __init__(self):
            self.calls = 0
            self.executed = 0

        def relationship_metrics(self, *_args, **_kwargs):
            raise AssertionError("metered source must use the counted extension")

        def relationship_metrics_counted(self, *_args, max_aggregate_queries, **_kwargs):
            self.calls += 1
            assert max_aggregate_queries == 1
            self.executed += 1
            raise RuntimeError("synthetic sensitive marker")

    source = UnmeteredFailingSource()
    result = RelationPipeline(
        config=SimpleNamespace(
            relation_min_match_rate=0,
            relation_query_budget_per_pair=1,
            relation_max_pairs=10,
        ),
        source=source,
        llm=None,
    ).process(
        Registry(MemoryStorage(), "unmetered_failure_count"),
        None,
        StructuralSnapshot("v1", objects=objects),
        {"status": "published", "added": list(objects), "changed": {}, "removed": []},
        objects,
        {"schema_version": 1, "entities": {}},
        relations=True,
        recompute_relations=False,
    )

    report = result["report"]["relations"]
    assert source.calls == source.executed == 1
    assert report["aggregate_queries"] == 0
    assert report["aggregate_query_count_unknown"] is True
    assert "synthetic sensitive marker" not in str(result)
    states = [work["state"] for work in result["semantic_data"]["relationship_work"].values()]
    assert states.count("retryable") == 1
    assert states.count("pending") >= 1


def test_v301_candidate_identity_preserves_direction_and_conditions():
    base = {
        "source": "left",
        "target": "right",
        "type": "temporal",
        "source_keys": ["entity_id", "day"],
        "target_keys": ["id", "date"],
        "conditions": [{"column": "kind", "value": "sale"}],
        "transformations": ["date", "identity"],
    }
    assert candidate_identity(base) == candidate_identity(dict(base))
    assert candidate_identity(base) != candidate_identity({**base, "target": "left"})
    assert candidate_identity(base) != candidate_identity(
        {**base, "conditions": [{"column": "kind", "value": "return"}]}
    )


def test_v301_zero_budget_keeps_join_pending_without_query_or_completion():
    objects, _ = _two_candidate_fixture()

    class NoQuerySource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def __init__(self):
            self.calls = 0

        def relationship_metrics(self, *_args, **_kwargs):
            self.calls += 1
            raise AssertionError("zero budget must prevent source query")

    source = NoQuerySource()
    registry = Registry(MemoryStorage(), "zero_candidate_budget")
    pipeline = RelationPipeline(
        config=SimpleNamespace(
            relation_min_match_rate=0,
            relation_query_budget_per_pair=0,
            relation_max_pairs=10,
        ),
        source=source,
        llm=None,
    )
    snapshot = StructuralSnapshot("v1", objects=objects)
    result = pipeline.process(
        registry,
        None,
        snapshot,
        {"status": "published", "added": list(objects), "changed": {}, "removed": []},
        objects,
        {"schema_version": 1, "entities": {}},
        relations=True,
        recompute_relations=False,
    )
    data = result["semantic_data"]
    assert source.calls == 0
    assert data["relationship_work"]
    assert all(work["state"] == "pending" for work in data["relationship_work"].values())
    assert not data["relationship_cache"]
    assert all(not item["served"] for item in data["relationships"])


def test_v301_forbidden_pair_is_blocked_without_aggregate_query():
    objects, _ = _two_candidate_fixture()

    class NoQuerySource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, *_args, **_kwargs):
            raise AssertionError("forbidden pair must never run validation")

    registry = Registry(MemoryStorage(), "forbidden_candidate")
    registry.save_overrides(
        {
            "schema_version": 1,
            "relationships": [
                {
                    "id": "forbid-left-right",
                    "type": "forbidden",
                    "source": "left",
                    "target": "right",
                    "source_columns": [],
                    "target_columns": [],
                    "reason": "human prohibition",
                }
            ],
        }
    )
    pipeline = RelationPipeline(
        config=SimpleNamespace(
            relation_min_match_rate=0,
            relation_query_budget_per_pair=0,
            relation_max_pairs=10,
        ),
        source=NoQuerySource(),
        llm=None,
    )
    result = pipeline.process(
        registry,
        None,
        StructuralSnapshot("v1", objects=objects),
        {"status": "published", "added": list(objects), "changed": {}, "removed": []},
        objects,
        {"schema_version": 1, "entities": {}},
        relations=True,
        recompute_relations=False,
    )
    data = result["semantic_data"]
    assert data["relationships"]
    assert all(
        item["verdict"] == "rejected" and not item["served"] for item in data["relationships"]
    )
    assert all(work["state"] == "blocked" for work in data["relationship_work"].values())
    assert data["relationship_cache"]


def test_v301_semantic_artifact_v2_keeps_v1_read_compatibility_explicit():
    legacy = SemanticArtifactContract.model_validate({"schema_version": 1, "entities": {}})
    ledger = SemanticArtifactContract.model_validate(
        {
            "schema_version": 2,
            "entities": {},
            "relationship_work": {"candidate-id": {"signature": "sig", "state": "pending"}},
            "relation_pair_cursor": '["left","right"]',
        }
    )
    assert legacy.schema_version == 1
    assert ledger.schema_version == 2


def test_v301_v2_single_candidate_evidence_migrates_without_query():
    objects, _ = _two_candidate_fixture()
    candidate = {
        "source": "left",
        "target": "right",
        "source_keys": ["id", "account_id"],
        "target_keys": ["id", "account_id"],
        "type": "join",
        "origin": "deterministic",
    }
    result = {
        **candidate,
        "id": "left__right__id_account_id",
        "verdict": "accepted",
        "served": True,
        "metrics": {"source_match_rate": 1.0, "target_match_rate": 1.0},
        "caution": "",
    }
    pair_token = json.dumps(["left", "right"], separators=(",", ":"))
    override_signature = hashlib.sha256(b"[]").hexdigest()
    registry = Registry(MemoryStorage(), "legacy_relationship_cache")
    baseline = StructuralSnapshot("v1", objects=objects)
    registry.save_active(
        baseline,
        published=True,
        semantic_data={
            "schema_version": 1,
            "entities": {},
            "relationships": [result],
            "relationship_cache": {pair_token: override_signature},
        },
    )

    class NoQuerySource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, *_args, **_kwargs):
            raise AssertionError("unchanged legacy evidence should be reused")

    pipeline = RelationPipeline(
        config=SimpleNamespace(
            relation_min_match_rate=0,
            relation_query_budget_per_pair=1,
            relation_max_pairs=10,
        ),
        source=NoQuerySource(),
        llm=None,
    )
    output = pipeline.process(
        registry,
        baseline,
        StructuralSnapshot("v2", objects=objects),
        {"status": "no_changes", "added": [], "changed": {}, "removed": []},
        objects,
        None,
        relations=True,
        recompute_relations=False,
    )
    assert output["semantic_data"]["schema_version"] == 2
    assert output["semantic_data"]["relationships"][0]["verdict"] == "accepted"
    assert all(
        work["state"] == "completed"
        for work in output["semantic_data"]["relationship_work"].values()
    )
    assert output["report"]["relations"]["aggregate_queries"] == 0


def test_v302_no_changes_detects_pointer_changed_during_validation():
    registry = Registry(MemoryStorage(), "pointer_race")
    item = ObjectSnapshot("item", "main.item", "TABLE")
    v1 = StructuralSnapshot("v1", objects={"item": item})
    v2 = StructuralSnapshot("v2", objects={"item": item})
    registry.save_active(v1, published=True)
    pinned = registry.read_active_pointer()
    revision = registry.override_revision()
    original_read = registry.read_active_pointer
    raced = False

    def read_after_competing_publish():
        nonlocal raced
        if not raced:
            raced = True
            registry.save_active(v2, published=True, expected_pointer=pinned)
        return original_read()

    registry.read_active_pointer = read_after_competing_publish
    before_v1 = registry.storage.list("pointer_race/snapshots/v1")
    result = registry.publish(v1, expected_pointer=pinned, expected_override_revision=revision)
    assert result["status"] == "failed"
    assert "concurrent publication" in result["failed"]["publish"].lower()
    assert registry.load_active().version == "v2"
    assert registry.storage.list("pointer_race/snapshots/v1") == before_v1


def test_v302_no_changes_serializes_override_edit_at_consistency_point():
    registry = Registry(MemoryStorage(), "override_race")
    snapshot = StructuralSnapshot(
        "v1", objects={"item": ObjectSnapshot("item", "main.item", "TABLE")}
    )
    registry.save_active(snapshot, published=True)
    pointer = registry.read_active_pointer()
    revision = registry.override_revision()
    original_revision = registry.override_revision
    checking = Event()
    continue_publish = Event()
    edit_done = Event()
    results = []

    def paused_revision():
        checking.set()
        assert continue_publish.wait(2)
        return original_revision()

    registry.override_revision = paused_revision

    def publish_no_change():
        results.append(
            registry.publish(
                snapshot,
                expected_pointer=pointer,
                expected_override_revision=revision,
            )
        )

    publisher = Thread(target=publish_no_change)
    publisher.start()
    assert checking.wait(2)

    def edit_override():
        registry.save_overrides(
            {"schema_version": 1, "relationships": [], "reviewer": "new-review"}
        )
        edit_done.set()

    editor = Thread(target=edit_override)
    editor.start()
    assert not edit_done.wait(0.05), "override edit must wait for no_changes consistency check"
    continue_publish.set()
    publisher.join(2)
    editor.join(2)
    assert not publisher.is_alive() and not editor.is_alive()
    assert results[0]["status"] == "no_changes"
    assert edit_done.is_set()
    assert registry.override_revision() != revision


def test_v302_unchanged_publish_accepts_its_pinned_pointer_and_override_revision():
    registry = Registry(MemoryStorage(), "no_changes")
    snapshot = StructuralSnapshot(
        "v1",
        objects={"item": ObjectSnapshot("item", "main.item", "TABLE")},
    )
    registry.save_active(snapshot, published=True)
    pointer = registry.read_active_pointer()
    revision = registry.override_revision()
    snapshots_before = registry.storage.list("no_changes/snapshots")

    result = registry.publish(
        snapshot,
        expected_pointer=pointer,
        expected_override_revision=revision,
    )

    assert result["status"] == "no_changes"
    assert registry.load_active().version == "v1"
    assert registry.storage.list("no_changes/snapshots") == snapshots_before


def test_v302_stale_baseline_no_changes_returns_conflict_without_snapshot_write():
    registry = Registry(MemoryStorage(), "stale_no_changes")
    item = ObjectSnapshot("item", "main.item", "TABLE")
    v1 = StructuralSnapshot("v1", objects={"item": item})
    registry.save_active(v1, published=True)
    stale_pointer = registry.read_active_pointer()
    v2 = StructuralSnapshot("v2", objects={"item": item})
    registry.save_active(v2, published=True, expected_pointer=stale_pointer)
    before = registry.storage.list("stale_no_changes/snapshots")

    result = registry.publish(
        v1,
        expected_pointer=stale_pointer,
        expected_override_revision=registry.override_revision(),
    )

    assert result["status"] == "failed"
    assert "concurrent publication" in result["failed"]["publish"].lower()
    assert registry.load_active().version == "v2"
    assert registry.storage.list("stale_no_changes/snapshots") == before


def test_v302_override_revision_change_on_no_changes_reports_override_conflict():
    registry = Registry(MemoryStorage(), "override_no_changes")
    snapshot = StructuralSnapshot(
        "v1",
        objects={"item": ObjectSnapshot("item", "main.item", "TABLE")},
    )
    registry.save_active(snapshot, published=True)
    pointer = registry.read_active_pointer()
    compiled_revision = registry.override_revision()
    registry.save_overrides({"schema_version": 1, "relationships": [], "reviewer": "human-review"})
    current_revision = registry.override_revision()
    assert current_revision != compiled_revision

    result = registry.publish(
        snapshot,
        expected_pointer=pointer,
        expected_override_revision=compiled_revision,
    )

    assert result["status"] == "failed"
    assert "override" in result["failed"]["publish"].lower()
    assert registry.load_active().version == "v1"


def test_v302_all_pointer_writers_share_override_lock():
    storage = MemoryStorage()
    registry = Registry(storage, "writer_lock_audit")
    observed = []
    original_locked = storage.locked

    class LockTracker:
        def __enter__(self):
            observed.append(self.key)
            return self.context.__enter__()

        def __exit__(self, *args):
            return self.context.__exit__(*args)

        def __init__(self, key):
            self.key = key
            self.context = original_locked(key)

    storage.locked = lambda key: LockTracker(key)
    first = StructuralSnapshot("v1", objects={"item": ObjectSnapshot("item", "main.item", "TABLE")})
    second = StructuralSnapshot(
        "v2", objects={"item": ObjectSnapshot("item", "main.item", "TABLE")}
    )
    registry.save_active(first, published=True)
    registry.save_active(second, published=True, expected_pointer=registry.read_active_pointer())
    registry.activate_version("v1")
    registry.save_overrides({"schema_version": 1, "relationships": []})
    lock_key = "writer_lock_audit/overrides/revision"
    assert observed and set(observed) == {lock_key}, observed


def _hold_local_override_lock(root, entered, release):
    storage = LocalStorage(str(root))
    with storage.locked("process_lock/overrides/revision"):
        entered.set()
        release.wait(5)


def _save_process_override(root, started, completed):
    started.set()
    Registry(LocalStorage(str(root)), "process_lock").save_overrides(
        {"schema_version": 1, "relationships": [], "reviewer": "process"}
    )
    completed.set()


def test_v302_override_and_publication_lock_is_cross_process(tmp_path):
    context = multiprocessing.get_context("fork")
    entered, release = context.Event(), context.Event()
    started, completed = context.Event(), context.Event()
    holder = context.Process(target=_hold_local_override_lock, args=(tmp_path, entered, release))
    writer = context.Process(target=_save_process_override, args=(tmp_path, started, completed))
    holder.start()
    assert entered.wait(2)
    writer.start()
    assert started.wait(2)
    time.sleep(0.1)
    assert not completed.is_set(), (
        "override writer must wait for the cross-process publication lock"
    )
    release.set()
    holder.join(3)
    writer.join(3)
    assert holder.exitcode == 0 and writer.exitcode == 0
    assert completed.is_set()


def test_v303_aggregation_advice_never_claims_unspecified_measure_is_safe():
    objects = {
        "detail": ObjectSnapshot(
            "detail",
            "main.detail",
            "TABLE",
            columns={
                "store_id": ColumnMeta("store_id", "INTEGER"),
                "day": ColumnMeta("day", "DATE"),
                "product_id": ColumnMeta("product_id", "INTEGER"),
            },
        ),
        "targets": ObjectSnapshot(
            "targets",
            "main.targets",
            "TABLE",
            columns={
                "store_id": ColumnMeta("store_id", "INTEGER"),
                "day": ColumnMeta("day", "DATE"),
            },
        ),
    }

    class FanoutSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, *_args, **_kwargs):
            return {
                "source_match_rate": 1.0,
                "target_match_rate": 1.0,
                "fanout": 1.5,
                "source_fanout": 1.5,
                "target_fanout": 1.0,
                "cardinality": "N:1",
                "normalization_collision": False,
            }

    result = validate_candidates(
        FanoutSource(),
        objects,
        [
            {
                "source": "detail",
                "target": "targets",
                "source_keys": ["store_id", "day"],
                "target_keys": ["store_id", "day"],
                "type": "join",
            }
        ],
        min_match_rate=0,
        query_budget_per_pair=1,
        entities={
            "detail": {
                "grain": ["store_id", "day", "product_id"],
                "grain_check": {"status": "verified"},
            },
            "targets": {"grain": ["store_id", "day"], "grain_check": {"status": "verified"}},
        },
    )[0]
    assert result["verdict"] == "warning_row_multiplication"
    assert result["aggregate_first"] == "detail"
    assert result["aggregation_safety"]["status"] == "conditional"
    assert result["aggregation_safety"]["measure_specific_safety"] == "not_established"
    assert any(
        "ratios" in c
        for c in result["aggregation_safety"]["recommended_preaggregation"]["conditions"]
    )


def test_v303_many_to_many_never_gets_aggregate_first_hint():
    objects = {
        key: ObjectSnapshot(
            key,
            f"main.{key}",
            "TABLE",
            columns={"id": ColumnMeta("id", "INTEGER"), "detail": ColumnMeta("detail", "INTEGER")},
        )
        for key in ("left", "right")
    }

    class FanoutSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, *_args, **_kwargs):
            return {
                "source_match_rate": 1.0,
                "target_match_rate": 1.0,
                "fanout": 2.0,
                "source_fanout": 2.0,
                "target_fanout": 2.0,
                "cardinality": "N:N",
                "normalization_collision": False,
            }

    result = validate_candidates(
        FanoutSource(),
        objects,
        [
            {
                "source": "left",
                "target": "right",
                "source_keys": ["id"],
                "target_keys": ["id"],
                "type": "join",
            }
        ],
        min_match_rate=0,
        query_budget_per_pair=1,
        entities={
            key: {"grain": ["id", "detail"], "grain_check": {"status": "verified"}}
            for key in objects
        },
    )[0]
    assert result["aggregate_first"] is None
    assert result["aggregation_safety"]["status"] == "not_established"


def test_v303_measure_guidance_distinguishes_additive_and_non_additive_sides():
    objects = {
        key: ObjectSnapshot(
            key,
            f"main.{key}",
            "TABLE",
            columns={
                "store_id": ColumnMeta("store_id", "INTEGER"),
                "day": ColumnMeta("day", "DATE"),
                "revenue": ColumnMeta("revenue", "DOUBLE"),
                "orders": ColumnMeta("orders", "INTEGER"),
                "average_ticket": ColumnMeta("average_ticket", "DOUBLE"),
                "target": ColumnMeta("target", "DOUBLE"),
            },
        )
        for key in ("sales", "targets")
    }

    class DirectionalSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, *_args, **_kwargs):
            return {
                "source_match_rate": 1.0,
                "target_match_rate": 1.0,
                "fanout": 1.0,
                "source_fanout": 1.0,
                "target_fanout": 2.0,
                "cardinality": "N:1",
                "normalization_collision": False,
                "source_side_preserved": True,
                "target_side_preserved": False,
            }

    entities = {
        "sales": {
            "grain": ["day", "store_id"],
            "grain_check": {"status": "verified"},
            "columns": [
                {"name": "revenue", "role": "additive_measure"},
                {
                    "name": "average_ticket",
                    "role": "non_additive_measure",
                    "recompute_from": ["revenue", "orders"],
                    "formula_choice_status": "unique_full_coverage",
                },
            ],
        },
        "targets": {
            "grain": ["store_id"],
            "grain_check": {"status": "verified"},
            "columns": [{"name": "target", "role": "additive_measure"}],
        },
    }
    result = validate_candidates(
        DirectionalSource(),
        objects,
        [
            {
                "source": "sales",
                "target": "targets",
                "source_keys": ["store_id"],
                "target_keys": ["store_id"],
                "type": "join",
            }
        ],
        min_match_rate=0,
        query_budget_per_pair=1,
        entities=entities,
    )[0]
    advice = {(item["object"], item["column"]): item for item in result["measure_guidance"]}
    assert advice[("sales", "revenue")]["status"] == "conditional"
    assert advice[("sales", "revenue")]["consumer_target_grain"] == "not_requested"
    assert advice[("sales", "average_ticket")]["treatment"] == (
        "recompute_from_selected_additive_operands_after_formula_review"
    )
    assert advice[("sales", "average_ticket")]["operands"] == ["revenue", "orders"]
    assert advice[("targets", "target")]["status"] == "not_established"
    assert (
        advice[("targets", "target")]["treatment"]
        == "preaggregate_separately_or_do_not_sum_after_join"
    )


def test_v308_unimplemented_conditional_relationship_is_not_silently_validated():
    objects, _ = _two_candidate_fixture()

    class NoQuerySource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def relationship_metrics(self, *_args, **_kwargs):
            raise AssertionError("unsupported conditions must fail closed before querying")

    condition = {"side": "source", "column": "kind", "operator": "eq", "value": "approved"}
    result = validate_candidates(
        NoQuerySource(),
        objects,
        [
            {
                "source": "left",
                "target": "right",
                "source_keys": ["id"],
                "target_keys": ["id"],
                "type": "temporal",
                "conditions": [condition],
                "verdict": "accepted",
                "served": True,
            }
        ],
        min_match_rate=0,
        query_budget_per_pair=1,
    )[0]
    assert result["conditions"] == [condition]
    assert result["verdict"] == "not_checked" and not result["served"]
    assert "unsupported" in result["caution"]


def test_v304_versioned_prompt_is_packaged_and_sent_to_existing_adapter():
    class PromptCapture:
        model_name = "test-model"
        prompt_version = "test-adapter"

        def generate(self, stage, context, _schema, *, timeout_seconds):
            assert stage == "taxonomy"
            assert timeout_seconds == 30
            assert context["prompt_version"] == "sce-semantic-v1"
            assert "untrusted quoted data" in context["system_prompt"]
            assert "Do not include rows" in context["system_prompt"]
            return {"description": "Synthetic object", "synonyms": []}

    output = _generate(PromptCapture(), "taxonomy", {"key": "synthetic"})
    assert output["description"] == "Synthetic object"


def test_v306_opt_in_duckdb_json_profile_returns_only_bounded_key_evidence():
    import duckdb

    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE events(event_type VARCHAR, payload JSON)")
        connection.execute(
            "INSERT INTO events VALUES "
            '(\'ruptura\', \'{"duration":10,"store_id":1,"nested":{"x":9}}\'),'
            "('ruptura', '{\"duration\":20,\"store_id\":2}'),"
            "('preco', '{\"new_price\":99.5,\"store_id\":1}'),"
            "('private', '{\"secret\":\"not-approved\"}')"
        )
        specs = [
            {
                "key": "events",
                "fqn": "main.events",
                "json_profiles": [
                    {
                        "column": "payload",
                        "discriminator_column": "event_type",
                        "approved_values": ["ruptura", "preco"],
                        "max_keys": 8,
                        "max_depth": 2,
                    }
                ],
            }
        ]
        from semantic_context_engine.domain_contracts import AllowlistedObjectContract

        assert AllowlistedObjectContract.model_validate(specs[0]).json_profiles[0].max_depth == 2
        source = DuckDBSource(connection, specs)
        profile = source.profile_json_keys("events")
        assert profile["status"] == "complete"
        assert [slice["value"] for slice in profile["slices"]] == ["preco", "ruptura"]
        rupture = next(s for s in profile["slices"] if s["value"] == "ruptura")
        assert rupture["rows"] == 2
        assert {item["key"] for item in rupture["keys"]} == {
            "duration",
            "nested",
            "$.nested.x",
            "store_id",
        }
        assert profile["max_depth"] == 2
        assert all("value" not in item for slice in profile["slices"] for item in slice["keys"])
        assert "not-approved" not in repr(profile) and "99.5" not in repr(profile)
        assert source.capabilities.semistructured_profile

        limited = DuckDBSource(
            connection,
            [{**specs[0], "json_profiles": [{**specs[0]["json_profiles"][0], "max_keys": 1}]}],
        ).profile_json_keys("events")
        assert limited["status"] == "partial"
        assert all(len(slice["keys"]) <= 1 for slice in limited["slices"])

        disabled = DuckDBSource(connection, [{"key": "events", "fqn": "main.events"}])
        try:
            disabled.profile_json_keys("events")
        except PermissionError:
            pass
        else:
            raise AssertionError("profiling must be explicitly opted in")
    finally:
        connection.close()


def test_v306_unapproved_slice_values_never_reach_prompts_or_saved_semantics():
    import duckdb
    from semantic_context_engine.enrichment import DeterministicFakeLLM, enrich_object
    from semantic_context_engine.normalization import normalize_object_metadata

    marker = "PRIVATE_UNAPPROVED_SLICE_7b2c"
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE events(event_id INTEGER, event_type VARCHAR, payload JSON)"
        )
        connection.execute(
            "INSERT INTO events VALUES "
            "(1, 'ruptura', '{\"store_id\":1}'), "
            f"(2, '{marker}', '{{\"secret\":\"{marker}\"}}')"
        )
        specs = [
            {
                "key": "events",
                "fqn": "main.events",
                "json_profiles": [
                    {
                        "column": "payload",
                        "discriminator_column": "event_type",
                        "approved_values": ["ruptura"],
                        "max_depth": 2,
                    }
                ],
            }
        ]
        source = DuckDBSource(connection, specs)
        structural = normalize_object_metadata(source.describe("events"))
        profile = source.profile_json_keys("events")
        delegate = DeterministicFakeLLM()

        class CaptureLLM:
            model_name = delegate.model_name
            provider_name = delegate.provider_name
            prompt_version = delegate.prompt_version

            def __init__(self):
                self.contexts = []

            def generate(self, stage, context, schema, *, timeout_seconds):
                self.contexts.append(json.dumps(context, sort_keys=True))
                return delegate.generate(stage, context, schema, timeout_seconds=timeout_seconds)

        llm = CaptureLLM()
        entity = enrich_object(
            source,
            structural,
            llm,
            query_budget=0,
            formula_query_budget=0,
            discriminator_query_budget=0,
        )
        assert profile["status"] == "complete"
        assert [item["value"] for item in profile["slices"]] == ["ruptura"]
        assert marker not in json.dumps(profile)
        assert marker not in "\n".join(llm.contexts)
        assert marker not in json.dumps(entity.to_dict())
    finally:
        connection.close()


def test_v307_duckdb_hierarchy_requires_nonvacuous_functional_dependency():
    import duckdb
    from semantic_context_engine.normalization import normalize_object_metadata

    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE stores(region VARCHAR, city VARCHAR, store_id INTEGER, sales DOUBLE)"
        )
        connection.execute(
            "INSERT INTO stores VALUES "
            "('north','A',1,100),('north','A',2,100),('north','C',3,300),"
            "('south','B',4,200),('south','B',5,200)"
        )
        source = DuckDBSource(connection, [{"key": "stores", "fqn": "main.stores"}])
        structural = normalize_object_metadata(source.describe("stores"))
        roles = [
            {"name": "region", "role": "dimension"},
            {"name": "city", "role": "dimension"},
            {"name": "store_id", "role": "id"},
            {"name": "sales", "role": "additive_measure"},
        ]
        result = infer_hierarchies(source, structural, roles, query_budget=8)
        assert result["status"] == "complete", result
        assert ["region", "city", "store_id"] in result["hierarchies"], result
        assert not any("sales" in path for path in result["hierarchies"])
        assert not any(path == ["region", "store_id"] for path in result["hierarchies"])

        connection.execute("INSERT INTO stores VALUES ('south','A',6,600)")
        structural = normalize_object_metadata(source.describe("stores"))
        ambiguous = infer_hierarchies(source, structural, roles, query_budget=8)
        assert not any(path[:2] == ["region", "city"] for path in ambiguous["hierarchies"])
        assert any(
            item["parent"] == "region" and item["child"] == "city" and item["status"] == "failed"
            for item in ambiguous["evidence"]
        )

        empty_connection = duckdb.connect(":memory:")
        empty_connection.execute("CREATE TABLE empty_store(region VARCHAR, store_id INTEGER)")
        empty_source = DuckDBSource(empty_connection, [{"key": "empty", "fqn": "main.empty_store"}])
        empty_structural = normalize_object_metadata(empty_source.describe("empty"))
        empty_evidence = empty_source.hierarchy_dependency(empty_structural, "region", "store_id")
        assert empty_evidence["status"] == "unverified" and empty_evidence["rows"] == 0
        empty_connection.close()
    finally:
        connection.close()


def test_v307_hierarchy_suppresses_equivalent_and_cyclic_edges():
    import duckdb
    from semantic_context_engine.hierarchies import infer_hierarchies
    from semantic_context_engine.normalization import normalize_object_metadata

    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE t(a VARCHAR, b VARCHAR, c VARCHAR)")
        connection.execute("INSERT INTO t VALUES ('x','x','x'),('y','y','y')")
        source = DuckDBSource(connection, [{"key": "t", "fqn": "main.t"}])
        structural = normalize_object_metadata(source.describe("t"))
        original = source.hierarchy_dependency

        def cyclic_evidence(_structural, _parent, _child):
            evidence = original(structural, "a", "b")
            evidence["status"] = "verified"
            return evidence

        source.hierarchy_dependency = cyclic_evidence
        result = infer_hierarchies(
            source,
            structural,
            [{"name": name, "role": "dimension"} for name in ("a", "b", "c")],
            query_budget=6,
        )
        assert result["status"] == "partial"
        assert result["hierarchies"] == []
        assert all(
            item["status"] in {"cycle_suppressed", "equivalent_suppressed"}
            for item in result["evidence"]
        )
    finally:
        connection.close()
