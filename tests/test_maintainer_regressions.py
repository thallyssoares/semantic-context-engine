"""End-to-end regressions for final maintainer review findings."""

import duckdb
from types import SimpleNamespace

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.models import ColumnMeta, ObjectSnapshot, StructuralSnapshot
from semantic_context_engine.pipeline import RelationPipeline
from semantic_context_engine.registry import Registry
from semantic_context_engine.runtime import RuntimeView
from semantic_context_engine.sources.base import SourceCapabilities
from semantic_context_engine.sources.duckdb import DuckDBSource
from semantic_context_engine.storage import MemoryStorage


def _engine(namespace):
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE items(item_id INTEGER, amount DOUBLE)")
    objects = [{"key": "items", "fqn": "main.items"}]
    config = SemanticConfig(
        {
            "namespace": namespace,
            "source": {"type": "duckdb"},
            "objects": objects,
            "storage": {"uri": "memory://"},
        }
    )
    registry = Registry(MemoryStorage(), namespace)
    source = DuckDBSource(connection, objects)
    return connection, registry, source, SemanticEngine(config, registry, source)


def test_sync_no_changes_rejects_concurrent_pointer_publication():
    connection, registry, source, engine = _engine("sync_pointer_race")
    try:
        assert engine.sync(publish=True)["status"] == "published"
        baseline = registry.load_active()
        pinned_pointer = registry.read_active_pointer()
        original_describe = source.describe_many
        raced = False
        snapshots_after_competitor = []

        def publish_during_source_read(keys):
            nonlocal raced
            result = original_describe(keys)
            if not raced:
                raced = True
                competing = StructuralSnapshot(
                    "competing_pointer_version", objects=dict(baseline.objects)
                )
                registry.save_active(competing, published=True, expected_pointer=pinned_pointer)
                snapshots_after_competitor.extend(
                    registry.storage.list("sync_pointer_race/snapshots")
                )
            return result

        source.describe_many = publish_during_source_read
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert "concurrent publication" in report["failed"]["publish"].lower()
        assert registry.load_active().version == "competing_pointer_version"
        assert registry.storage.list("sync_pointer_race/snapshots") == snapshots_after_competitor
    finally:
        connection.close()


def test_sync_no_changes_rejects_concurrent_override_revision_edit():
    connection, registry, source, engine = _engine("sync_override_race")
    try:
        assert engine.sync(publish=True)["status"] == "published"
        active_version = registry.load_active().version
        original_describe = source.describe_many
        raced = False

        def edit_override_during_source_read(keys):
            nonlocal raced
            result = original_describe(keys)
            if not raced:
                raced = True
                registry.save_overrides(
                    {"schema_version": 1, "relationships": [], "reviewer": "concurrent"}
                )
            return result

        source.describe_many = edit_override_during_source_read
        snapshots_before = registry.storage.list("sync_override_race/snapshots")
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert "override" in report["failed"]["publish"].lower()
        assert registry.load_active().version == active_version
        assert registry.storage.list("sync_override_race/snapshots") == snapshots_before
    finally:
        connection.close()


def test_same_version_semantic_change_is_conflict_and_keeps_immutable_bytes():
    registry = Registry(MemoryStorage(), "same_version_semantic_conflict")
    snapshot = StructuralSnapshot("immutable_v1", objects={})
    original_semantic = {"schema_version": 1, "entities": {}}
    registry.save_active(snapshot, published=True, semantic_data=original_semantic)
    pointer = registry.read_active_pointer()
    revision = registry.override_revision()
    semantic_path = "same_version_semantic_conflict/snapshots/immutable_v1/semantic.json"
    bytes_before = registry.storage.read_text(semantic_path)
    snapshots_before = registry.storage.list("same_version_semantic_conflict/snapshots")

    result = registry.publish(
        snapshot,
        semantic_data={"schema_version": 2, "entities": {}},
        expected_pointer=pointer,
        expected_override_revision=revision,
    )

    assert result["status"] == "failed", result
    assert "immutable snapshot version" in result["failed"]["publish"].lower()
    assert registry.storage.read_text(semantic_path) == bytes_before
    assert registry.storage.list("same_version_semantic_conflict/snapshots") == snapshots_before
    assert registry.load_semantic("immutable_v1") == original_semantic


def test_reused_metrics_refresh_guidance_for_semantics_and_human_overrides(tmp_path):
    fact = ObjectSnapshot(
        "fact",
        "main.fact",
        "TABLE",
        columns={
            name: ColumnMeta(name, dtype, nullable=False)
            for name, dtype in {
                "store_id": "INTEGER",
                "day": "DATE",
                "amount": "DOUBLE",
                "sum_num": "DOUBLE",
                "sum_den": "DOUBLE",
                "rate": "DOUBLE",
            }.items()
        },
        fingerprint="fact-fingerprint",
    )
    stores = ObjectSnapshot(
        "stores",
        "main.stores",
        "TABLE",
        columns={"store_id": ColumnMeta("store_id", "INTEGER", nullable=False)},
        fingerprint="stores-fingerprint",
    )
    objects = {"fact": fact, "stores": stores}

    def semantic_column(name, role, recompute_from=None, formula_choice_status=None):
        return {
            "name": name,
            "family": "measure" if "measure" in role else "key",
            "role": role,
            "description": "Synthetic field",
            "recompute_from": list(recompute_from or []),
            "evidence": "Synthetic fixture",
            **({"formula_choice_status": formula_choice_status} if formula_choice_status else {}),
        }

    first_entities = {
        "fact": {
            "key": "fact",
            "description": "Synthetic fact",
            "synonyms": [],
            "grain": ["store_id", "day"],
            "grain_check": {"status": "verified"},
            "time_column": "day",
            "families": {
                "key": ["store_id", "day"],
                "measure": ["amount", "sum_num", "sum_den", "rate"],
            },
            "limitations": [],
            "status": "proposed",
            "provenance": {},
            "columns": [
                semantic_column("store_id", "id"),
                semantic_column("day", "date"),
                semantic_column("amount", "additive_measure"),
                semantic_column("sum_num", "additive_measure"),
                semantic_column("sum_den", "additive_measure"),
                semantic_column(
                    "rate",
                    "non_additive_measure",
                    ["sum_num", "sum_den"],
                    "unique_full_coverage",
                ),
            ],
            "hierarchies": [],
            "hierarchy_evidence": [],
            "formula_coverage": [],
            "discriminator_grain_evidence": [],
        },
        "stores": {
            "key": "stores",
            "description": "Synthetic stores",
            "synonyms": [],
            "grain": ["store_id"],
            "grain_check": {"status": "verified"},
            "time_column": None,
            "families": {"key": ["store_id"]},
            "limitations": [],
            "status": "proposed",
            "provenance": {},
            "columns": [semantic_column("store_id", "id")],
            "hierarchies": [],
            "hierarchy_evidence": [],
            "formula_coverage": [],
            "discriminator_grain_evidence": [],
        },
    }

    class CountedMetricsSource:
        capabilities = SourceCapabilities(relationship_aggregate=True)

        def __init__(self):
            self.calls = 0

        def relationship_metrics(self, *_args, **_kwargs):
            self.calls += 1
            return {
                "source_match_rate": 1.0,
                "target_match_rate": 1.0,
                "fanout": 2.0,
                "source_fanout": 2.0,
                "target_fanout": 1.0,
                "source_side_preserved": True,
                "target_side_preserved": True,
                "cardinality": "N:1",
            }

    source = CountedMetricsSource()
    config = SimpleNamespace(
        relation_min_match_rate=0.5,
        relation_query_budget_per_pair=2,
        relation_max_pairs=10,
    )
    registry = Registry(MemoryStorage(), "guidance_reuse")
    pipeline = RelationPipeline(config=config, source=source, llm=None)
    first_snapshot = StructuralSnapshot("g1", objects=objects)
    first = pipeline.process(
        registry,
        None,
        first_snapshot,
        {"status": "published", "added": ["fact", "stores"], "changed": {}, "removed": []},
        objects,
        {"schema_version": 1, "entities": first_entities},
        True,
        False,
    )
    first_semantic = first["semantic_data"]
    first_relation = next(
        item for item in first_semantic["relationships"] if item.get("type") == "join"
    )
    assert first_relation["aggregate_first"] is None, first_relation
    assert first_relation["aggregation_safety"]["status"] == "not_established"
    assert first_relation["aggregation_safety"]["recommended_preaggregation"] is None
    first_guidance = {item["column"]: item for item in first_relation["measure_guidance"]}
    assert first_guidance["amount"]["status"] == "conditional"
    assert first_guidance["rate"]["operands"] == ["sum_num", "sum_den"]
    assert source.calls == 1
    registry.save_active(first_snapshot, published=True, semantic_data=first_semantic)

    revised_entities = {
        **first_entities,
        "fact": {
            **first_entities["fact"],
            "grain": ["day"],
            "columns": [
                {**column, "role": "non_additive_measure"}
                if column["name"] == "amount"
                else {
                    **column,
                    **(
                        {
                            "recompute_from": ["sum_num", "sum_den"],
                            "formula_choice_status": "unverified",
                        }
                        if column["name"] == "rate"
                        else {}
                    ),
                }
                for column in first_entities["fact"]["columns"]
            ],
        },
    }
    recompiled_snapshot = StructuralSnapshot("g2", objects=objects)
    second = pipeline.process(
        registry,
        first_snapshot,
        recompiled_snapshot,
        {"status": "published", "added": [], "changed": {}, "removed": []},
        objects,
        {"schema_version": 2, "entities": revised_entities},
        True,
        False,
    )
    second_relation = next(
        item for item in second["semantic_data"]["relationships"] if item.get("type") == "join"
    )
    second_guidance = {item["column"]: item for item in second_relation["measure_guidance"]}
    assert source.calls == 1, "semantic edits must not reissue measured relationship SQL"
    assert second["report"]["relations"]["aggregate_queries"] == 0
    assert second_guidance["amount"]["status"] == "not_established"
    assert second_guidance["sum_num"]["status"] == "not_established"
    assert second_guidance["rate"]["status"] == "not_established"
    assert second_relation["metrics"] == first_relation["metrics"]

    registry.publish(
        recompiled_snapshot,
        semantic_data=second["semantic_data"],
        expected_pointer=registry.read_active_pointer(),
        expected_override_revision=registry.override_revision(),
    )
    tool = RuntimeView(registry.storage, registry.namespace).as_tool()
    stale_after_grain_change = tool(["fact", "stores"])["data"]["cruzamentos_entre_eles"]
    stale_after_grain_change = next(
        item
        for item in stale_after_grain_change
        if {item["origem"], item["destino"]} == {"fact", "stores"}
    )
    changed_grain_guidance = {
        item["column"]: item for item in stale_after_grain_change["orientacao_medidas"]
    }
    assert changed_grain_guidance["amount"]["status"] == "not_established"
    assert changed_grain_guidance["sum_num"]["status"] == "not_established"
    assert changed_grain_guidance["rate"]["status"] == "not_established"
    assert stale_after_grain_change["agregar_antes"] is None
    assert stale_after_grain_change["aggregation_safety"]["status"] == "stale"
    assert stale_after_grain_change["aggregation_safety"]["recommended_preaggregation"] is None
    assert source.calls == 1, "runtime freshness checks must not reissue measured relationship SQL"

    registry.save_overrides(
        {
            "schema_version": 1,
            "relationships": [],
            "objects": {
                "fact": {
                    "grain": ["day"],
                    "columns": {
                        "amount": {"role": "non_additive_measure"},
                        "rate": {
                            "role": "non_additive_measure",
                            "formula": {
                                "expression": "SUM(sum_num) / SUM(sum_den)",
                                "recompute_from": ["sum_num", "sum_den"],
                                "aggregation": "ratio_of_sums",
                            },
                        },
                    },
                }
            },
        }
    )
    stale = tool(["fact", "stores"])["data"]["cruzamentos_entre_eles"]
    stale_row = next(
        item for item in stale if {item["origem"], item["destino"]} == {"fact", "stores"}
    )
    assert stale_row["orientacao_medidas"] == []
    assert stale_row["orientacao_medidas_status"] == "stale"
    assert "stale" in stale_row["cuidado"]
    assert stale_row["agregar_antes"] is None
    assert stale_row["aggregation_safety"]["status"] == "stale"
    assert stale_row["aggregation_safety"]["recommended_preaggregation"] is None
    assert source.calls == 1, "runtime freshness checks must not query measured relationship SQL"

    latest = registry.load_active()
    third_snapshot = StructuralSnapshot("g3", objects=objects)
    refreshed = pipeline.process(
        registry,
        latest,
        third_snapshot,
        {"status": "no_changes", "added": [], "changed": {}, "removed": []},
        objects,
        second["semantic_data"],
        True,
        False,
    )
    refreshed_relation = next(
        item for item in refreshed["semantic_data"]["relationships"] if item.get("type") == "join"
    )
    assert source.calls == 1
    assert (
        refreshed_relation["measure_guidance_signature"]
        != second_relation["measure_guidance_signature"]
    )
    refreshed_publish = registry.publish(
        third_snapshot,
        semantic_data=refreshed["semantic_data"],
        expected_pointer=registry.read_active_pointer(),
        expected_override_revision=registry.override_revision(),
    )
    assert refreshed_publish["status"] == "published"
    current_row = tool(["fact", "stores"])["data"]["cruzamentos_entre_eles"]
    current_row = next(
        item for item in current_row if {item["origem"], item["destino"]} == {"fact", "stores"}
    )
    guidance = {item["column"]: item for item in current_row["orientacao_medidas"]}
    assert current_row["orientacao_medidas_status"] == "current"
    assert guidance["rate"]["operands"] == ["sum_num", "sum_den"]
    assert guidance["sum_num"]["status"] == "not_established"
