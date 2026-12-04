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
                "CHANNEL": "VARCHAR",
                "REGION": "VARCHAR",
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
                        ("CHANNEL", "dimension"),
                        ("REGION", "dimension"),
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


def _runtime_coverage_status(
    tmp_path,
    coverage_rows,
    *,
    approved_values=("web", "store"),
    approved_domains=None,
    include_result=False,
):
    cfg, registry, _engine = _published_formula_catalog(tmp_path)
    registry.save_overrides(
        _override_doc(
            {
                "expression": "SUM(NUM) / SUM(DEN)",
                "operator": "ratio_of_sums",
                "operands": ["NUM", "DEN"],
                "aggregation": "ratio_of_sums",
            }
        )
    )
    semantic = registry.load_semantic()
    entity = semantic["entities"]["metrics"]
    entity["formula_coverage"] = coverage_rows
    # Approved slice IDs already exist in the persisted discriminator policy
    # evidence. Reuse those IDs instead of adding another persisted copy.
    domains = approved_domains
    if domains is None and approved_values is not None:
        domains = {"CHANNEL": approved_values}
    if domains is not None:
        entity["discriminator_grain_evidence"] = [
            {
                "discriminator": discriminator,
                "approved_values": list(values),
                "status": "verified",
                "slices": [],
            }
            for discriminator, values in domains.items()
        ]
    active = registry.load_active()
    registry.storage.write_json(
        f"{cfg.namespace}/snapshots/{active.version}/semantic.json", semantic
    )
    result = RuntimeView(registry.storage, cfg.namespace).as_tool()(["metrics"], columns=["RATE"])[
        "data"
    ]["objetos"][0]
    if include_result:
        return result
    row = result["colunas"][0]
    return row["formula_contract"]["coverage_status"]


def test_runtime_requires_same_approved_slice_domain_across_formula_operands(tmp_path):
    def evidence(column, identities):
        return {
            "column": column,
            "discriminator": "CHANNEL",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": [{"slice": identity, "rows": 1, "non_null": 1} for identity in identities],
        }

    status = _runtime_coverage_status(
        tmp_path,
        [evidence("NUM", ["web", "store"]), evidence("DEN", ["web", "other"])],
    )
    assert status == "partial"


def test_runtime_compares_slice_identities_within_each_discriminator(tmp_path):
    domains = {"CHANNEL": ("web", "store"), "REGION": ("north", "south")}
    coverage = [
        {
            "column": operand,
            "discriminator": discriminator,
            "status": "measured",
            "expected_slice_count": len(identities),
            "slices": [{"slice": identity, "rows": 1, "non_null": 1} for identity in identities],
        }
        for operand in ("NUM", "DEN")
        for discriminator, identities in domains.items()
    ]

    status = _runtime_coverage_status(
        tmp_path, coverage, approved_domains=domains, approved_values=None
    )
    assert status == "complete"


def test_runtime_requires_every_approved_discriminator_domain(tmp_path):
    domains = {"CHANNEL": ("web", "store"), "REGION": ("north", "south")}
    coverage = [
        {
            "column": operand,
            "discriminator": "CHANNEL",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": [
                {"slice": identity, "rows": 1, "non_null": 1} for identity in domains["CHANNEL"]
            ],
        }
        for operand in ("NUM", "DEN")
    ]

    status = _runtime_coverage_status(
        tmp_path, coverage, approved_domains=domains, approved_values=None
    )
    assert status == "partial"


def test_runtime_preserves_invalid_identity_flag_when_sanitizing_coverage(tmp_path):
    coverage = [
        {
            "column": operand,
            "discriminator": "CHANNEL",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": [
                {"slice": "web", "rows": 1, "non_null": 1},
                {"slice": "store", "rows": 1, "non_null": 1},
                {
                    "slice": "private-unapproved-marker",
                    "rows": 99,
                    "non_null": 99,
                    "payload": "secret-marker",
                },
            ],
        }
        for operand in ("NUM", "DEN")
    ]
    result = _runtime_coverage_status(tmp_path, coverage, include_result=True)
    row = result["colunas"][0]
    assert row["formula_contract"]["coverage_status"] == "partial"
    assert "private-unapproved-marker" not in repr(result)
    assert "secret-marker" not in repr(result)
    assert all(
        item["status"] == "unverified" and len(item["slices"]) == 2
        for item in result["formula_coverage"]
    )


def test_runtime_legacy_count_only_coverage_is_not_complete(tmp_path):
    def evidence(column):
        return {
            "column": column,
            "discriminator": "CHANNEL",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": [
                {"rows": 1, "non_null": 1},
                {"rows": 1, "non_null": 1},
            ],
        }

    status = _runtime_coverage_status(tmp_path, [evidence("NUM"), evidence("DEN")])
    assert status == "partial"


def test_runtime_identity_rows_without_approved_domain_are_not_complete(tmp_path):
    def evidence(column):
        return {
            "column": column,
            "discriminator": "CHANNEL",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": [
                {"slice": "web", "rows": 1, "non_null": 1},
                {"slice": "store", "rows": 1, "non_null": 1},
            ],
        }

    status = _runtime_coverage_status(
        tmp_path, [evidence("NUM"), evidence("DEN")], approved_values=None
    )
    assert status == "partial"


def test_runtime_conflicting_duplicate_coverage_records_are_not_complete(tmp_path):
    def evidence(column, identities):
        return {
            "column": column,
            "discriminator": "CHANNEL",
            "status": "measured",
            "expected_slice_count": 2,
            "slices": [{"slice": identity, "rows": 1, "non_null": 1} for identity in identities],
        }

    result = _runtime_coverage_status(
        tmp_path,
        [
            evidence("NUM", ["web", "store"]),
            evidence("DEN", ["web", "store"]),
            evidence("DEN", ["web", "other"]),
        ],
        include_result=True,
    )
    assert result["colunas"][0]["formula_contract"]["coverage_status"] == "partial"
    den_rows = [row for row in result["formula_coverage"] if row["column"] == "DEN"]
    assert len(den_rows) == 2
    assert all(row["status"] == "unverified" and row["slices"] == [] for row in den_rows)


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
