import pytest

from semantic_context_engine.artifacts import validate_structural_artifact
from semantic_context_engine.diff import diff_structural
from semantic_context_engine.domain_contracts import FormulaContract
from semantic_context_engine.errors import (
    SnapshotValidationError,
    UnsupportedSnapshotVersionError,
)
from semantic_context_engine.models import (
    StructuralSnapshot,
)
from semantic_context_engine.normalization import (
    canonical_ddl,
    extract_dependencies,
    normalize_object_metadata,
)
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import MemoryStorage


def _obj(key="view", fqn="analytics.view", *, columns=None, constraints=None):
    cols = columns or {"id": "INTEGER"}
    return normalize_object_metadata(
        {
            "key": key,
            "fqn": fqn,
            "object_type": "VIEW",
            "columns": cols,
            "ddl_raw": "CREATE VIEW analytics.view AS SELECT id FROM raw.events",
            "declared_constraints": constraints or [],
        },
        dialect="duckdb",
    )


def test_ast_dependencies_exclude_ctes_self_references_and_deduplicate_with_dialect():
    ddl = """CREATE VIEW analytics.v AS
      WITH staged AS (SELECT * FROM raw.base),
      again AS (SELECT * FROM staged JOIN analytics.v ON TRUE)
      SELECT * FROM again JOIN raw.base ON TRUE"""
    dependencies = extract_dependencies(ddl, ddl, dialect="duckdb")
    assert dependencies == {"RAW.BASE"}


def test_normalizer_derives_dependencies_only_when_source_does_not_supply_them():
    ddl = "CREATE VIEW analytics.view AS SELECT * FROM raw.events"
    obj = normalize_object_metadata(
        {
            "key": "view",
            "fqn": "analytics.view",
            "object_type": "VIEW",
            "columns": {"id": "INTEGER"},
            "ddl_raw": ddl,
            "dependencies": None,
        },
        dialect="duckdb",
    )
    assert obj.dependencies == {"RAW.EVENTS"}


def test_canonical_diff_reports_column_and_constraint_changes_deterministically():
    original = _obj()
    changed = _obj(
        columns={"id": "BIGINT", "region": "VARCHAR"},
        constraints=[
            {"type": "primary_key", "columns": ["id"]},
        ],
    )
    result = diff_structural(
        StructuralSnapshot("v1", objects={"view": original}),
        StructuralSnapshot("v2", objects={"view": changed}),
    )
    assert result["changed"] == {"view": ["columns", "declared_constraints"]}


def test_pre_version_structural_artifact_is_validated_migrated_in_memory():
    old_shape = {
        "version": "v1",
        "published_at": None,
        "objects": {
            "view": {
                "key": "view",
                "fqn": "analytics.view",
                "object_type": "VIEW",
                "columns": {
                    "id": {
                        "name": "id",
                        "data_type": "INTEGER",
                        "nullable": True,
                        "comment": None,
                    }
                },
                "ddl_canonical": "CREATE VIEW analytics.view AS SELECT id FROM raw.events",
                "fingerprint": "abc",
            },
        },
    }
    artifact = validate_structural_artifact(old_shape)
    assert artifact.schema_version == 1
    assert artifact.objects["view"].dependencies == []
    assert "schema_version" not in old_shape


def test_structural_artifact_unknown_and_unsupported_versions_fail_closed():
    with pytest.raises(SnapshotValidationError, match="Invalid structural snapshot"):
        validate_structural_artifact(
            {"schema_version": 1, "version": "v", "objects": {}, "unknown": True}
        )
    with pytest.raises(UnsupportedSnapshotVersionError, match="schema_version 9"):
        validate_structural_artifact({"schema_version": 9, "version": "v", "objects": {}})


def test_registry_reads_legacy_and_writes_versioned_structural_artifacts():
    storage = MemoryStorage()
    registry = Registry(storage, "contracts")
    legacy = {
        "version": "old",
        "published_at": None,
        "objects": {},
        "discovered_order": [],
    }
    storage.write_json("contracts/snapshots/old/structural.json", legacy)
    assert registry.load_snapshot("old").version == "old"
    registry.save_active(StructuralSnapshot("new", objects={}), published=True)
    stored = storage.read_json("contracts/snapshots/new/structural.json")
    assert stored["schema_version"] == 1


def test_column_nullability_and_comment_are_fingerprinted_and_reported():
    base = normalize_object_metadata(
        {
            "key": "view",
            "fqn": "analytics.view",
            "object_type": "VIEW",
            "columns": {
                "id": {
                    "data_type": "INTEGER",
                    "nullable": True,
                    "comment": "identifier",
                }
            },
            "ddl_raw": "CREATE VIEW analytics.view AS SELECT id FROM raw.events",
        },
        dialect="duckdb",
    )
    changed = normalize_object_metadata(
        {
            "key": "view",
            "fqn": "analytics.view",
            "object_type": "VIEW",
            "columns": {
                "id": {
                    "data_type": "INTEGER",
                    "nullable": False,
                    "comment": "primary identifier",
                }
            },
            "ddl_raw": "CREATE VIEW analytics.view AS SELECT id FROM raw.events",
        },
        dialect="duckdb",
    )
    assert base.fingerprint != changed.fingerprint
    result = diff_structural(
        StructuralSnapshot("v1", objects={"view": base}),
        StructuralSnapshot("v2", objects={"view": changed}),
    )
    assert result["changed"] == {"view": ["columns"]}


def test_nested_ctes_quoted_identifiers_and_multiple_schemas_extract_only_physical_tables():
    ddl = """CREATE VIEW "ANALYTICS"."V_EVENTS" AS
      WITH src AS (SELECT "PAYLOAD":"kind"::STRING AS "KIND", * EXCLUDE ("INTERNAL") FROM "RAW"."EVENTS"),
      nested AS (SELECT OBJECT_CONSTRUCT('kind', "KIND") AS obj
                 FROM src JOIN "ANALYTICS"."V_EVENTS" self ON TRUE)
      SELECT * FROM nested
      WHERE NOT EXISTS (SELECT 1 FROM "RAW"."BLOCKED" b WHERE b.id = 1)"""
    canonical, error = canonical_ddl(ddl, "snowflake")
    assert error is None
    assert (
        canonical
        == """CREATE VIEW "ANALYTICS"."V_EVENTS" AS WITH src AS (SELECT CAST(GET_PATH("PAYLOAD", 'kind') AS VARCHAR) AS "KIND", * EXCLUDE ("INTERNAL") FROM "RAW"."EVENTS"), nested AS (SELECT OBJECT_CONSTRUCT('kind', "KIND") AS obj FROM src JOIN "ANALYTICS"."V_EVENTS" AS self ON TRUE) SELECT * FROM nested WHERE NOT EXISTS(SELECT 1 FROM "RAW"."BLOCKED" AS b WHERE b.id = 1)"""
    )
    assert extract_dependencies(canonical, ddl, dialect="snowflake") == {
        "RAW.EVENTS",
        "RAW.BLOCKED",
    }


def test_invalid_ddl_sync_reports_unavailable_lineage_and_preserves_published_active():
    from semantic_context_engine.config import SemanticConfig
    from semantic_context_engine.engine import SemanticEngine
    from semantic_context_engine.sources.fake import FakeSource

    class InvalidDDLSource(FakeSource):
        def describe_many(self, keys=None):
            rows = super().describe_many(keys)
            for key, original in list(rows.items()):
                row = dict(original)
                row["ddl_raw"] = f"CREATE VIEW {row['fqn']} AS SELECT FROM ("
                row["dependencies"] = None
                rows[key] = row
            return rows

    source = InvalidDDLSource()
    metadata = source.describe_many()
    cfg = SemanticConfig(
        {
            "namespace": "bad-ddl",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": key, "fqn": value["fqn"]} for key, value in metadata.items()],
        }
    )
    from semantic_context_engine.registry import Registry

    registry = Registry(MemoryStorage(), cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=source)
    first = engine.sync(publish=True)
    active_version = registry.load_active().version
    assert first["status"] == "published"
    assert first["ddl_unavailable"]
    assert all(not registry.load_active().objects[key].dependencies for key in metadata)
    second = engine.sync(publish=True)
    assert second["status"] == "no_changes"
    assert second["ddl_unavailable"]
    assert registry.load_active().version == active_version


def test_aggregate_guard_rejects_nested_row_leaks_and_accepts_scalar_aggregate():
    from semantic_context_engine.sources.duckdb import assert_aggregate_only_query

    assert_aggregate_only_query(
        "WITH agg AS (SELECT COUNT(*) AS n FROM raw.events) SELECT * FROM agg"
    )
    with pytest.raises(ValueError, match="non-aggregate"):
        assert_aggregate_only_query("WITH leak AS (SELECT id FROM raw.events) SELECT * FROM leak")
    with pytest.raises(ValueError, match="non-aggregate"):
        assert_aggregate_only_query(
            "WITH agg AS (SELECT id, COUNT(*) AS n FROM raw.events) SELECT * FROM agg"
        )
    with pytest.raises(ValueError, match="non-aggregate"):
        assert_aggregate_only_query(
            "WITH agg AS (SELECT (SELECT id FROM raw.events) AS value FROM raw.other) SELECT * FROM agg"
        )


def test_aggregate_guard_handles_aliases_and_rejects_union_join_and_alias_row_leaks():
    from semantic_context_engine.sources.duckdb import assert_aggregate_only_query

    assert_aggregate_only_query(
        "WITH totals AS (SELECT COUNT(*) AS n FROM raw.events) SELECT t.* FROM totals AS t"
    )
    for query in (
        "WITH totals AS (SELECT COUNT(*) AS n FROM raw.events) "
        "SELECT t.n FROM totals AS t JOIN raw.events AS e ON TRUE",
        "WITH totals AS (SELECT COUNT(*) AS n FROM raw.events), "
        "leak AS (SELECT id FROM raw.events) SELECT n FROM totals UNION ALL SELECT id FROM leak",
        "WITH leak AS (SELECT id AS n FROM raw.events) SELECT x.n FROM leak AS x",
    ):
        with pytest.raises(ValueError, match="Aggregate query|non-aggregate"):
            assert_aggregate_only_query(query)


def test_invalid_active_snapshot_load_is_byte_preserving():
    import json
    from semantic_context_engine.errors import SnapshotValidationError

    storage = MemoryStorage()
    registry = Registry(storage, "invalid-active")
    version = "broken"
    active_path = registry.active_path
    snapshot_path = f"invalid-active/snapshots/{version}/structural.json"
    active_bytes = json.dumps({"version": version, "published_at": "fixed"}, separators=(",", ":"))
    invalid_bytes = json.dumps(
        {"schema_version": 1, "version": version, "objects": {}, "extra": "bad"},
        separators=(",", ":"),
    )
    storage.write_text_atomic(active_path, active_bytes)
    storage.write_text_atomic(snapshot_path, invalid_bytes)

    with pytest.raises(SnapshotValidationError):
        registry.load_active()
    assert storage.read_text(active_path) == active_bytes
    assert storage.read_text(snapshot_path) == invalid_bytes


def test_pydantic_boundary_contracts_validate_config_capabilities_reports_and_overrides():
    from pydantic import ValidationError as PydanticValidationError
    from semantic_context_engine.domain_contracts import SourceCapabilitiesContract
    from semantic_context_engine.engine import SemanticEngine
    from semantic_context_engine.errors import ConfigurationError
    from semantic_context_engine.config import SemanticConfig

    config = {
        "namespace": "typed",
        "source": {"type": "fake"},
        "storage": {"uri": "memory://"},
        "objects": [{"key": "item", "fqn": "main.item"}],
    }
    with pytest.raises(ConfigurationError, match="unsupported fields"):
        SemanticConfig({**config, "surprise": True})
    with pytest.raises(PydanticValidationError):
        SourceCapabilitiesContract.model_validate({"ddl": True, "mystery": True})

    report = SemanticEngine._validated_report(
        {
            "status": "dry_run",
            "added": ["item"],
            "relations": {"pairs_computed": 0},
        }
    )
    assert report["status"] == "dry_run"
    assert report["relations"] == {"pairs_computed": 0}
    with pytest.raises(PydanticValidationError):
        SemanticEngine._validated_report({"status": "success"})

    registry = Registry(MemoryStorage(), "strict-overrides")
    with pytest.raises(ValueError, match="unsupported fields"):
        registry.save_overrides({"schema_version": 1, "relationships": [], "mystery": "x"})
    assert not registry.storage.exists(registry.overrides_path)


def test_formula_contract_preserves_legacy_unknown_and_requires_explicit_operator_arity():
    legacy = FormulaContract.model_validate({"recompute_from": ["den", "num"]})
    assert legacy.operator == "unknown"
    assert legacy.operands == []
    with pytest.raises(ValueError):
        FormulaContract.model_validate({"operator": "ratio_of_sums", "operands": ["x", "y", "z"]})
    explicit = FormulaContract.model_validate(
        {
            "operator": "ratio_of_sums",
            "operands": ["den", "num"],
            "proposal_status": "proposed",
            "schema_status": "valid",
            "coverage_status": "unverified",
            "numerical_evidence_status": "not_measured",
            "approval_status": "not_approved",
        }
    )
    assert explicit.operands == ["den", "num"]
    with pytest.raises(ValueError, match="conflicts with aggregation"):
        FormulaContract.model_validate(
            {
                "operator": "sum",
                "aggregation": "ratio_of_sums",
                "operands": ["num"],
            }
        )
    with pytest.raises(ValueError, match="conflicts with aggregation"):
        FormulaContract.model_validate(
            {
                "operator": "ratio_of_sums",
                "aggregation": "additive",
                "operands": ["num", "den"],
            }
        )


def test_pydantic_semantic_artifact_rejects_unknown_entity_field():
    from semantic_context_engine.domain_contracts import SemanticArtifactContract
    from pydantic import ValidationError as PydanticValidationError

    valid_entity = {
        "key": "sales",
        "description": "Sales",
        "synonyms": [],
        "grain": ["id"],
        "grain_check": {},
        "time_column": None,
        "columns": [],
        "families": {},
        "limitations": [],
        "status": "proposed",
        "provenance": {},
    }
    artifact = SemanticArtifactContract.model_validate(
        {"schema_version": 1, "entities": {"sales": valid_entity}}
    )
    assert artifact.entities["sales"].key == "sales"
    malformed = {**valid_entity, "unexpected": True}
    with pytest.raises(PydanticValidationError):
        SemanticArtifactContract.model_validate(
            {"schema_version": 1, "entities": {"sales": malformed}}
        )


def test_domain_error_categories_are_public_and_distinct():
    from semantic_context_engine.errors import (
        ProviderError,
        SemanticContextError,
        SourceError,
        StorageError,
        UnsupportedCapabilityError,
    )

    assert all(
        issubclass(error, SemanticContextError)
        for error in (
            SourceError,
            StorageError,
            ProviderError,
            UnsupportedCapabilityError,
        )
    )
    assert len({SourceError, StorageError, ProviderError, UnsupportedCapabilityError}) == 4
