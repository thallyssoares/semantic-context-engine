"""Focused structural behavior tests retained from the original increment suite."""

from copy import deepcopy

import pytest

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.diff import diff_structural
from semantic_context_engine.models import StructuralSnapshot
from semantic_context_engine.normalization import (
    compute_fingerprint,
    normalize_object_metadata,
)
from semantic_context_engine.sources.fake import FakeSource


@pytest.fixture
def fake_source():
    return FakeSource()


@pytest.fixture
def sample_objects(fake_source):
    return {key: normalize_object_metadata(raw) for key, raw in fake_source.describe_many().items()}


@pytest.fixture
def baseline_snapshot(sample_objects):
    return StructuralSnapshot(
        version="baseline",
        objects={k: sample_objects[k] for k in ("vendas_diarias", "lojas")},
    )


@pytest.fixture
def candidate_snapshot_with_new(sample_objects):
    return StructuralSnapshot(version="candidate", objects=sample_objects)


@pytest.fixture
def candidate_snapshot_same(sample_objects):
    return StructuralSnapshot(
        version="same",
        objects={k: sample_objects[k] for k in ("vendas_diarias", "lojas")},
    )


def test_11_first_sync_dry_run_has_no_active_snapshot(fake_source, tmp_path):
    raw = fake_source.describe_many()
    config = SemanticConfig(
        {
            "namespace": "increment1",
            "source": {"type": "fake"},
            "objects": [{"key": key, "fqn": item["fqn"]} for key, item in raw.items()],
            "storage": {"uri": str(tmp_path)},
        }
    )
    engine = SemanticEngine(config, source=fake_source)

    report = engine.sync(publish=False)

    assert report["status"] == "dry_run"
    assert set(report["added"]) == set(raw)
    assert report["failed"] == {}
    assert engine._registry.load_active() is None


def test_12_identical_snapshot_is_no_changes(baseline_snapshot, candidate_snapshot_same):
    diff = diff_structural(baseline_snapshot, candidate_snapshot_same)
    assert diff["status"] == "no_changes"
    assert diff["added"] == []
    assert diff["changed"] == {}
    assert set(diff["unchanged"]) == set(baseline_snapshot.objects)


def test_13_new_allowlisted_object_does_not_change_existing_objects(
    baseline_snapshot, candidate_snapshot_with_new
):
    diff = diff_structural(baseline_snapshot, candidate_snapshot_with_new)
    assert diff["added"] == ["metas_mensais"]
    assert set(diff["unchanged"]) == {"vendas_diarias", "lojas"}


def test_16_tool_comment_is_removed_from_canonical_ddl_and_fingerprint(fake_source):
    original = deepcopy(fake_source.describe("vendas_diarias"))
    with_comment = normalize_object_metadata(original)
    original["ddl_raw"] = original["ddl_raw"].replace(
        ' /* {"app":"dbt","dbt_version":"1.11.2"} */', ""
    )
    without_comment = normalize_object_metadata(original)

    assert with_comment.ddl_raw != without_comment.ddl_raw
    assert with_comment.ddl_canonical == without_comment.ddl_canonical
    assert with_comment.fingerprint == without_comment.fingerprint
    assert "dbt_version" in with_comment.ddl_raw
    assert "dbt_version" not in with_comment.ddl_canonical


def test_17_parseable_create_ddl_is_canonical_and_dependencies_remain(fake_source):
    raw = fake_source.describe("vendas_diarias")
    obj = normalize_object_metadata(raw)
    assert obj.ddl_error is None
    assert obj.ddl_canonical.startswith("CREATE VIEW")
    assert "DEMO.SILVER.VENDAS" in obj.dependencies
    assert obj.ddl_raw == raw["ddl_raw"]


def test_18_unparseable_or_non_create_ddl_is_preserved_with_diagnostic():
    raw = {
        "key": "invalid_view",
        "fqn": "PUBLIC.VIEW_TEST",
        "object_type": "VIEW",
        "columns": {"COL": "VARCHAR"},
        "ddl_raw": "SELECT * FROM NONE_EXISTENT_TABLE; (unclosed paren",
    }
    obj = normalize_object_metadata(raw)
    assert obj.ddl_canonical == raw["ddl_raw"]
    assert obj.ddl_error
    assert obj.dependencies == set()


def test_19_comment_removal_preserves_sql_comment_markers_inside_literals():
    base = {
        "key": "literal_view",
        "fqn": "DEMO.PUBLIC.LITERAL_VIEW",
        "object_type": "VIEW",
        "columns": {"DASH": "VARCHAR", "BLOCK": "VARCHAR"},
    }
    ddl = "CREATE VIEW literal_view AS SELECT 'left--right' AS dash, '/* keep */' AS block"
    with_comments = normalize_object_metadata(
        {
            **base,
            "ddl_raw": ddl + " /* actual block comment */ -- actual line comment\n",
        }
    )
    without_comments = normalize_object_metadata({**base, "ddl_raw": ddl})

    assert with_comments.ddl_error is None
    assert "left--right" in with_comments.ddl_canonical
    assert "/* keep */" in with_comments.ddl_canonical
    assert "actual block comment" not in with_comments.ddl_canonical
    assert "actual line comment" not in with_comments.ddl_canonical
    assert with_comments.ddl_canonical == without_comments.ddl_canonical
    assert with_comments.fingerprint == without_comments.fingerprint


def test_fingerprint_is_deterministic_for_equal_inputs():
    args = dict(
        fqn="DEMO.GOLD.VW_TEST",
        object_type="VIEW",
        description="Teste",
        hint=None,
        table_comment=None,
        columns={"A": "VARCHAR", "B": "NUMBER"},
        ddl_canonical="CREATE VIEW VW_TEST AS SELECT * FROM T",
        variant_keys=[],
    )
    assert compute_fingerprint(**args) == compute_fingerprint(**args)


def test_variant_discriminator_is_normalized_and_changes_fingerprint(fake_source):
    raw = deepcopy(fake_source.describe("vendas_diarias"))
    raw["columns"]["PAYLOAD"] = "JSON"
    raw["variant_discriminators"] = {"PAYLOAD": "PAYLOAD:type::string"}
    profiled = normalize_object_metadata(raw)
    unprofiled_raw = deepcopy(raw)
    unprofiled_raw["variant_discriminators"] = None
    unprofiled = normalize_object_metadata(unprofiled_raw)

    assert len(profiled.variant_keys) == 1
    assert profiled.variant_keys[0]["column"] == "PAYLOAD"
    assert profiled.variant_keys[0]["value_type"] == "string"
    assert profiled.fingerprint != unprofiled.fingerprint
