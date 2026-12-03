"""Regressions for public formula overrides and ambiguous slice evidence."""

import copy

import pytest
import yaml

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.enrichment import DeterministicFakeLLM
from semantic_context_engine.errors import ValidationError
from semantic_context_engine.registry import Registry
from semantic_context_engine.runtime import RuntimeView
from semantic_context_engine.sources.fake import FakeSource
from semantic_context_engine.storage import LocalStorage


def _published_formula_catalog(tmp_path):
    warehouse = {
        "metrics": {
            "key": "metrics",
            "fqn": "DEMO.GOLD.METRICS",
            "object_type": "TABLE",
            "description": "Synthetic metrics",
            "hint": "",
            "table_comment": None,
            "columns": {
                "RATE": "DOUBLE",
                "NUM": "DOUBLE",
                "DEN": "DOUBLE",
                "ID": "INTEGER",
            },
            "ddl_raw": "",
            "dependencies": [],
            "variant_discriminators": None,
        }
    }
    cfg = SemanticConfig(
        {
            "namespace": "formula_runtime_edges",
            "source": {"type": "fake"},
            "objects": [{"key": "metrics", "fqn": "DEMO.GOLD.METRICS"}],
            "storage": {"uri": str(tmp_path)},
        }
    )
    llm = DeterministicFakeLLM(
        {
            "families": {
                "columns": [
                    {
                        "name": name,
                        "family": "metrics",
                        "role": role,
                        "description": "",
                        "recompute_from": [],
                        "evidence": "synthetic fixture",
                    }
                    for name, role in (
                        ("RATE", "non_additive_measure"),
                        ("NUM", "additive_measure"),
                        ("DEN", "additive_measure"),
                        ("ID", "id"),
                    )
                ]
            },
            "synthesis": {"grain": ["ID"], "time_column": None, "limitations": []},
        }
    )
    registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=FakeSource(warehouse), llm=llm)
    report = engine.sync(publish=True, enrich=True, relations=False)
    assert report["status"] == "published", report
    return cfg, registry, engine


def _override_doc(formula, *, column_refs=None):
    column = {"role": "non_additive_measure", "formula": formula}
    if column_refs is not None:
        column["recompute_from"] = column_refs
    return {
        "schema_version": 1,
        "entities": {"metrics": {"columns": {"RATE": column}}},
        "relationships": [],
    }


def _runtime_formula(tmp_path, document):
    cfg, registry, _engine = _published_formula_catalog(tmp_path)
    registry.save_overrides(document)
    loaded = registry.load_overrides()
    view = RuntimeView(registry.storage, cfg.namespace)
    row = view.as_tool()(["metrics"], columns=["RATE"])["data"]["objetos"][0]["colunas"][0]
    return registry, loaded, row


def test_public_save_load_and_runtime_accept_explicit_operands_without_recompute_from(tmp_path):
    document = _override_doc(
        {
            "expression": "SUM(NUM) / SUM(DEN)",
            "operator": "ratio_of_sums",
            "operands": ["NUM", "DEN"],
            "aggregation": "ratio_of_sums",
        }
    )
    _registry, loaded, row = _runtime_formula(tmp_path, document)

    assert loaded["entities"]["metrics"]["columns"]["RATE"]["formula"]["operands"] == [
        "NUM",
        "DEN",
    ]
    assert row["formula"] == "SUM(NUM) / NULLIF(SUM(DEN), 0)"
    assert row["recalcular_de"] == ["NUM", "DEN"]
    assert row["formula_contract"]["approval_status"] == "approved"
    assert row["formula_contract"]["operands"] == ["NUM", "DEN"]


@pytest.mark.parametrize(
    "formula,column_refs",
    [
        (
            {
                "expression": "SUM(DEN) / SUM(NUM)",
                "operator": "ratio_of_sums",
                "operands": ["NUM", "DEN"],
                "recompute_from": ["DEN", "NUM"],
                "aggregation": "ratio_of_sums",
            },
            None,
        ),
        (
            {
                "expression": "SUM(NUM) / SUM(DEN)",
                "operator": "ratio_of_sums",
                "operands": ["NUM", "DEN"],
                "recompute_from": ["NUM", "DEN"],
                "aggregation": "ratio_of_sums",
            },
            ["DEN", "NUM"],
        ),
    ],
)
def test_public_save_rejects_conflicting_ordered_operand_representations(
    tmp_path, formula, column_refs
):
    _cfg, registry, _engine = _published_formula_catalog(tmp_path)
    with pytest.raises(ValidationError):
        registry.save_overrides(_override_doc(formula, column_refs=column_refs))


@pytest.mark.parametrize(
    "formula",
    [
        {
            "operator": "unknown",
            "recompute_from": ["NUM", "DEN"],
            "aggregation": "additive",
        },
        {
            "operator": "unknown",
            "recompute_from": ["NUM"],
            "aggregation": "ratio_of_sums",
        },
        {
            "operator": "sum",
            "recompute_from": ["NUM"],
            "aggregation": "ratio_of_sums",
        },
    ],
)
def test_public_save_rejects_operand_only_formula_with_bad_arity_or_aggregation(tmp_path, formula):
    _cfg, registry, _engine = _published_formula_catalog(tmp_path)
    with pytest.raises(ValidationError):
        registry.save_overrides(_override_doc(formula))


@pytest.mark.parametrize(
    "formula,column_refs",
    [
        (
            {
                "operator": "unknown",
                "recompute_from": ["NUM", "DEN"],
                "aggregation": "additive",
            },
            None,
        ),
        (
            {
                "operator": "unknown",
                "recompute_from": ["NUM"],
                "aggregation": "ratio_of_sums",
            },
            None,
        ),
        (
            {
                "operator": "sum",
                "recompute_from": ["NUM"],
                "aggregation": "ratio_of_sums",
            },
            None,
        ),
        (
            {
                "expression": "SUM(DEN) / SUM(NUM)",
                "operator": "ratio_of_sums",
                "operands": ["NUM", "DEN"],
                "recompute_from": ["DEN", "NUM"],
                "aggregation": "ratio_of_sums",
            },
            None,
        ),
        (
            {
                "expression": "SUM(NUM) / SUM(DEN)",
                "operator": "ratio_of_sums",
                "operands": ["NUM", "DEN"],
                "recompute_from": ["NUM", "DEN"],
                "aggregation": "ratio_of_sums",
            },
            ["DEN", "NUM"],
        ),
    ],
)
def test_runtime_fails_closed_for_invalid_persisted_formula_metadata(
    tmp_path, formula, column_refs
):
    cfg, registry, _engine = _published_formula_catalog(tmp_path)
    document = _override_doc(formula, column_refs=column_refs)
    # Model a previously persisted artifact written by an older/less strict
    # path. Normal public writes are separately asserted to reject these cases.
    registry.storage.write_text_atomic(
        registry.overrides_path, yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
    )
    view = RuntimeView(registry.storage, cfg.namespace)
    # Bypass only the registry's current schema validator so this exercises the
    # runtime's defensive boundary for already-persisted legacy content.
    view._registry.load_overrides = lambda: copy.deepcopy(document)
    view._registry.override_revision = lambda: "persisted-test-revision"
    row = view.as_tool()(["metrics"], columns=["RATE"])["data"]["objetos"][0]["colunas"][0]
    assert "formula" not in row
    assert "recalcular_de" not in row
    assert any(
        proposal["schema_status"] == "invalid" and proposal["approval_status"] == "not_approved"
        for proposal in row["formula_proposals"]
    )


@pytest.mark.parametrize(
    "numerator_slices",
    [
        [
            {"slice": "web", "rows": 5, "non_null": 5},
            {"slice": "web", "rows": 3, "non_null": 3},
        ],
        [
            {"rows": 5, "non_null": 5},
            {"slice": "web", "rows": 3, "non_null": 3},
        ],
    ],
)
def test_runtime_does_not_count_duplicate_or_unidentified_slice_rows_as_complete(
    tmp_path, numerator_slices
):
    cfg, registry, _engine = _published_formula_catalog(tmp_path)
    registry.save_overrides(
        _override_doc(
            {
                "expression": "SUM(NUM) / SUM(DEN)",
                "operator": "ratio_of_sums",
                "recompute_from": ["NUM", "DEN"],
                "aggregation": "ratio_of_sums",
            }
        )
    )
    semantic = registry.load_semantic()
    semantic["entities"]["metrics"]["formula_coverage"] = [
        {
            "column": "NUM",
            "discriminator": "channel",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": numerator_slices,
        },
        {
            "column": "DEN",
            "discriminator": "channel",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": [
                {"slice": "web", "rows": 5, "non_null": 5},
                {"slice": "store", "rows": 3, "non_null": 3},
            ],
        },
    ]
    active = registry.load_active()
    registry.storage.write_json(
        f"{cfg.namespace}/snapshots/{active.version}/semantic.json", semantic
    )

    row = RuntimeView(registry.storage, cfg.namespace).as_tool()(["metrics"], columns=["RATE"])[
        "data"
    ]["objetos"][0]["colunas"][0]
    assert row["formula_contract"]["coverage_status"] == "partial"
