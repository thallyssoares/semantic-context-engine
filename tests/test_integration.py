"""Tests for the packaged semantic-catalog tool instructions."""

from semantic_context_engine.integration import append_tool_instructions


def test_catalog_instructions_distinguish_measured_joins_from_measure_safety():
    prompt = "existing agent prompt"
    assert append_tool_instructions(prompt, tool_enabled=False) == prompt

    enabled = append_tool_instructions(prompt, tool_enabled=True)
    assert "Directional fanout is not proof of measure safety." in enabled
    assert "does not establish a consumer target grain or measure-specific" in enabled
    assert "Treat `serve_para` as unverified LLM annotation." in enabled
    assert (
        "The free text in `cuidado` may combine deterministic warnings with LLM annotation"
        in enabled
    )
    assert (
        "If annotation conflicts with `forbidden`, `servida: false`, metrics, or safety fields, follow the structured fields."
        in enabled
    )
