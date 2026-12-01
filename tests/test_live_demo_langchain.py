"""Deterministic full-pipeline BYOL tests with the optional LangChain extra."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("langchain_core")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "demo"))
from run_live_demo import run_live_demo
from run_vertical import ReferenceDemoLLM

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import PrivateAttr

from semantic_context_engine.integrations.langchain import LangChainStructuredLLM

# ----------------------------------------------------------------------
# Real LangChain BaseChatModel fakes. They run the SCE bridge and full pipeline
# deterministically; no provider transport or credentials are involved.
# ----------------------------------------------------------------------


class _PipelineChatModel(BaseChatModel):
    _delegate: Any = PrivateAttr()
    _structured_calls: int = PrivateAttr(default=0)
    model_name: str = "deterministic-test-model"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._delegate = ReferenceDemoLLM()

    @property
    def _llm_type(self) -> str:
        return "sce-deterministic-test"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="unused"))])

    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        assert include_raw is True
        stage_names = {
            "TaxonomyOutput": "taxonomy",
            "FamiliesOutput": "families",
            "SynthesisOutput": "synthesis",
            "GrainCorrectionOutput": "grain_correction",
            "RelationsOutput": "relations",
        }
        stage = stage_names[schema.__name__]

        def invoke(messages):
            self._structured_calls += 1
            human = next(item for item in messages if isinstance(item, HumanMessage))
            context = json.loads(human.content)
            parsed = self._delegate.generate(
                stage, context, schema.model_json_schema(), timeout_seconds=30
            )
            raw = AIMessage(
                content="deterministic fake",
                usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
                response_metadata={"provider": "test", "model_name": self.model_name},
            )
            return {"raw": raw, "parsed": parsed, "parsing_error": None}

        return RunnableLambda(invoke)


def test_byol_demo_wraps_real_basechatmodel_and_publishes_runtime():
    model = _PipelineChatModel()
    from examples.demo.run_live_demo import _as_structured_llm

    assert isinstance(_as_structured_llm(model), LangChainStructuredLLM)
    result = run_live_demo(llm=model, sampling_enabled=False)

    assert result["publication_status"] == "published", result
    assert result["runtime_status"] == "fresh", result
    assert result["runtime_available"] is True
    assert result["models"]["shared"]["calls"] == model._structured_calls > 0
    assert result["models"]["shared"]["stage_calls"]["relations"] > 0
    assert result["models"]["shared"]["token_usage"] == {
        "input_tokens": 3 * model._structured_calls,
        "output_tokens": 2 * model._structured_calls,
        "total_tokens": 5 * model._structured_calls,
    }


def test_byol_demo_routes_distinct_basechatmodels_to_enrichment_and_relations():
    enrichment_model = _PipelineChatModel()
    relations_model = _PipelineChatModel()
    result = run_live_demo(
        enrichment_llm=enrichment_model,
        relations_llm=relations_model,
        sampling_enabled=False,
    )

    assert result["publication_status"] == "published", result
    assert result["runtime_status"] == "fresh", result
    assert result["models"]["enrichment"]["calls"] == enrichment_model._structured_calls > 0
    assert result["models"]["enrichment"]["stage_calls"].keys() >= {
        "taxonomy",
        "families",
        "synthesis",
    }
    assert result["models"]["relationships"]["calls"] == relations_model._structured_calls > 0
    assert result["models"]["relationships"]["stage_calls"] == {
        "relations": relations_model._structured_calls
    }
    assert result["models"]["routing"] == {
        "enrichment": "enrichment",
        "relationships": "relationships",
    }


def test_byol_demo_none_false_and_core_protocol_classification():
    from examples.demo.run_live_demo import _as_structured_llm

    assert _as_structured_llm(None) is None
    assert _as_structured_llm(False) is False
    core_model = ReferenceDemoLLM()
    assert _as_structured_llm(core_model) is core_model
    with pytest.raises(TypeError, match="Model must be"):
        _as_structured_llm("not-a-model")
