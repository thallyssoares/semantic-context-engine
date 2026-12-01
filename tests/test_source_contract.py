"""Source capability and SQL dialect contract tests."""

import duckdb

from semantic_context_engine.models import ColumnMeta, ObjectSnapshot
from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.relations import validate_candidates
from semantic_context_engine.sources.base import (
    GrainAggregateSource,
    RelationshipAggregateSource,
    Source,
    SourceCapabilities,
)
from semantic_context_engine.sources.duckdb import DuckDBSource
from semantic_context_engine.sources.fake import FakeSource


def test_source_protocol_exposes_conservative_capabilities_and_dialect():
    fake = FakeSource()
    assert isinstance(fake, Source)
    assert fake.capabilities == SourceCapabilities(ddl=True)
    assert fake.dialect == "generic"

    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE item(id INTEGER)")
        source = DuckDBSource(connection, [{"key": "item", "fqn": "main.item"}])
        assert isinstance(source, Source)
        assert source.dialect == "duckdb"
        assert source.capabilities == SourceCapabilities(
            ddl=True,
            grain_aggregate=True,
            relationship_aggregate=True,
            semistructured_profile=True,
            hierarchy_aggregate=True,
            relationship_key_transforms=True,
            bounded_sampling=True,
            column_statistics=True,
        )
        assert isinstance(source, GrainAggregateSource)
        assert isinstance(source, RelationshipAggregateSource)
        structural = normalize_object_metadata(source.describe("item"), dialect=source.dialect)
        assert source.count_rows_and_distinct(structural, ["id"]) == (0, 0)
        assert connection.execute("SELECT 1").fetchone() == (1,), (
            "Source must not close consumer connection"
        )
    finally:
        connection.close()


def test_relationship_method_without_capability_is_not_invoked():
    objects = {
        key: ObjectSnapshot(
            key, f"main.{key}", "TABLE", columns={"id": ColumnMeta("id", "INTEGER")}
        )
        for key in ("left", "right")
    }

    class UndeclaredAggregate:
        calls = 0

        def relationship_metrics(self, *args):
            self.calls += 1
            raise AssertionError("undeclared capability must not be called")

    source = UndeclaredAggregate()
    result = validate_candidates(
        source,
        objects,
        [
            {
                "source": "left",
                "target": "right",
                "source_keys": ["id"],
                "target_keys": ["id"],
                "type": "join",
                "origin": "deterministic",
            }
        ],
        min_match_rate=0,
        query_budget_per_pair=1,
    )[0]
    assert result["served"] is False and result["verdict"] == "not_checked"
    assert source.calls == 0
