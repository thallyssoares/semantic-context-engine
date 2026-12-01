"""End-to-end demo across DuckDB, publication, human overrides and runtime."""

import runpy
import pytest


def test_synthetic_vertical_demo(tmp_path):
    demo = runpy.run_path("examples/demo/run_vertical.py")
    result = demo["run_demo"](str(tmp_path))
    assert result["objects"] == 4
    assert result["sales_grain"] == ["day", "store_id", "product_id", "channel"]
    assert result["formula_ratio_of_sums"] == pytest.approx(400 / 12)
    assert result["naive_mean_of_rates"] == 40
    assert result["target_naive_join"] == 700
    assert result["target_preaggregated"] == 400
    assert result["target_reference"] == 400
    assert result["event_temporal_join_rows"] == 4
    assert result["verified_hierarchy_count"] > 0
    assert result["temporal_relation_validated"] is True
    assert result["conditional_relation_validated"] is True
    assert result["incremental_queries_after_publish"] == 0
    assert result["human_formula_precedence"] == ["revenue", "orders"]
    assert result["forbidden_served"] is False
    assert result["instruction_block_attached"] is True
    assert result["runtime_without_source_or_provider"] == "fresh"
    assert result["provider_results"] == "unknown (fake-only demo)"
    assert result["agent_ab_quality"] == "unsupported"
    assert result["profile_status"] == "complete"
    assert result["approved_profile_slices"] == ["preco", "ruptura"]
