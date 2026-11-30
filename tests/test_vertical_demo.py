"""End-to-end demo across DuckDB, publication, human overrides and runtime."""

import runpy


def test_synthetic_vertical_demo(tmp_path):
    demo = runpy.run_path("examples/demo/run_vertical.py")
    result = demo["run_demo"](str(tmp_path))
    assert result["objects"] == 4
    assert set(result["grain_statuses"].values()) == {"verified"}
    assert result["accepted_relations"] > 0
    assert result["human_override_precedence"] == "Receita diária revisada pelo time."
    assert result["forbidden_served"] is False
    assert result["instruction_block_attached"] is True
    assert result["profile_status"] == "complete"
    assert result["approved_profile_slices"] == ["preco", "ruptura"]
