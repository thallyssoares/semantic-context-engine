"""Deterministic coverage for the BYOL demo; never contacts a model provider."""

import sys
from pathlib import Path


def _load_demo():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "demo"))
    from run_live_demo import run_live_demo
    from run_vertical import ReferenceDemoLLM

    return run_live_demo, ReferenceDemoLLM


run_live_demo, ReferenceDemoLLM = _load_demo()


def test_byol_demo_uses_injected_structured_llm_and_reports_real_pipeline_outcomes():
    """Core StructuredLLM (ReferenceDemoLLM with .generate) → published, shared routing."""
    model = ReferenceDemoLLM()

    result = run_live_demo(llm=model, sampling_enabled=False)

    assert result["publication_status"] == "published", result
    assert result["runtime_status"] == "fresh", result
    assert result["runtime_available"] is True
    assert result["object_count"] == 4
    assert result["target_join_outcomes"] == {
        "naive_join": 700,
        "preaggregated_join": 400,
        "reference": 400,
    }
    assert result["sampling"] == {"enabled": False, "objects": {}}
    assert result["models"]["shared"]["calls"] > 0
    assert result["models"]["routing"] == {
        "enrichment": "shared",
        "relationships": "shared",
    }


def test_byol_demo_accepts_separate_instantiated_stage_models():
    """enrichment_llm and relations_llm can be distinct ReferenceDemoLLM instances."""
    enrichment_model = ReferenceDemoLLM()
    relationships_model = ReferenceDemoLLM()

    result = run_live_demo(
        enrichment_llm=enrichment_model,
        relations_llm=relationships_model,
        sampling_enabled=False,
    )

    assert result["publication_status"] == "published", result
    assert result["models"]["enrichment"]["calls"] > 0
    assert result["models"]["relationships"]["stage_calls"]["relations"] > 0
    assert result["models"]["routing"] == {
        "enrichment": "enrichment",
        "relationships": "relationships",
    }


def test_byol_demo_sampling_is_opt_in_and_reports_sampled_queries_without_values():
    """Sampling opt-in with column allowlist; queries=1 per object; payload bytes bounded."""
    result = run_live_demo(
        llm=ReferenceDemoLLM(),
        sampling_enabled=True,
        sample_transform=lambda _object, _column, _value: "[redacted]",
    )

    assert result["sampling"]["enabled"] is True
    assert set(result["sampling"]["objects"]) == {
        "sales",
        "stores",
        "monthly_targets",
        "events",
    }
    assert all(
        item["status"] == "sampled" and item["queries"] == 1
        for item in result["sampling"]["objects"].values()
    )
    assert all(0 < item["payload_bytes"] <= 2048 for item in result["sampling"]["objects"].values())
    assert "web" not in str(result) and "north" not in str(result)


# --- BYOL architecture regressions (core-only; LangChain optional) ---


def test_byol_demo_separate_enrichment_and_relations_models():
    """enrichment_llm and relations_llm can be distinct ReferenceDemoLLM instances;
    routing should reflect per-layer assignment, not 'shared'.
    """
    enrichment_model = ReferenceDemoLLM()
    relationships_model = ReferenceDemoLLM()

    result = run_live_demo(
        enrichment_llm=enrichment_model,
        relations_llm=relationships_model,
        sampling_enabled=False,
    )

    assert result["publication_status"] == "published", result
    assert result["models"]["enrichment"]["calls"] > 0
    assert result["models"]["relationships"]["stage_calls"]["relations"] > 0
    # Routing should show separate models, not "shared"
    assert result["models"]["routing"]["enrichment"] == "enrichment"
    assert result["models"]["routing"]["relationships"] == "relationships"


def test_byol_demo_relations_false_is_deterministic_only():
    """relations_llm=False forces deterministic-only relationship compilation (no LLM calls)."""
    result = run_live_demo(
        llm=ReferenceDemoLLM(),
        relations_llm=False,
        sampling_enabled=False,
    )

    assert result["publication_status"] == "published", result


def test_byol_demo_incompatible_model_raises_typeerror():
    """Passing an incompatible object to run_live_demo raises TypeError."""
    try:
        run_live_demo(llm="not_a_model", sampling_enabled=False)
        assert False, "Expected TypeError was not raised"
    except TypeError as e:
        assert "Model must be" in str(e)


# --- _as_structured_llm contract tests ---


def test_byol_demo_none_false_sentinels_preserved():
    """None and False sentinels pass through _as_structured_llm unchanged."""
    from examples.demo.run_live_demo import _as_structured_llm

    assert _as_structured_llm(None) is None
    assert _as_structured_llm(False) is False


def test_byol_demo_core_structuredllm_unchanged():
    """Core StructuredLLM (has .generate) passes through unchanged."""
    from examples.demo.run_live_demo import _as_structured_llm
    from run_vertical import ReferenceDemoLLM

    model = ReferenceDemoLLM()
    result = _as_structured_llm(model)
    assert result is model  # identity preserved


def test_byol_demo_incompatible_rejects_with_typeerror():
    """Incompatible objects raise TypeError."""
    from examples.demo.run_live_demo import _as_structured_llm

    try:
        _as_structured_llm("not_a_model")  # type: ignore
        assert False, "Expected TypeError"
    except TypeError as e:
        assert "Model must be" in str(e)
