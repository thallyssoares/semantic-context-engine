import pytest

pytest.importorskip("langchain_core")
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import PrivateAttr

from semantic_context_engine.enrichment import TaxonomyOutput
from semantic_context_engine.errors import ProviderPermanentError
from semantic_context_engine.integrations.langchain import LangChainStructuredLLM

pytest.importorskip("langchain_core")


class StructuredFakeChatModel(BaseChatModel):
    _parsed: dict = PrivateAttr()
    _include_raw: bool = PrivateAttr(default=False)
    _schema: object = PrivateAttr(default=None)
    _messages: list = PrivateAttr(default_factory=list)

    def __init__(self, parsed=None, **kwargs):
        super().__init__(**kwargs)
        self._parsed = parsed or {"description": "Synthetic campaign", "synonyms": []}

    @property
    def _llm_type(self) -> str:
        return "structured-test"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="unused"))])

    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        self._schema = schema
        self._include_raw = include_raw

        def invoke(messages):
            self._messages = messages
            raw = AIMessage(
                content="",
                usage_metadata={"input_tokens": 9, "output_tokens": 4, "total_tokens": 13},
                response_metadata={
                    "model_name": "model-from-response",
                    "provider": "mock-provider",
                },
            )
            return {"raw": raw, "parsed": self._parsed, "parsing_error": None}

        return RunnableLambda(invoke)


class UnsupportedChatModel(StructuredFakeChatModel):
    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        raise NotImplementedError


def test_bridge_uses_sce_schema_revalidates_output_and_collects_metadata():
    model = StructuredFakeChatModel()
    bridge = LangChainStructuredLLM(model)
    result = bridge.generate(
        "taxonomy",
        {"key": "campaigns", "system_prompt": "SCE prompt"},
        TaxonomyOutput.model_json_schema(),
        timeout_seconds=30,
    )
    assert result == {"description": "Synthetic campaign", "synonyms": []}
    assert model._schema is TaxonomyOutput
    assert model._include_raw is True
    assert model._messages[0].content == "SCE prompt"
    assert bridge.provider_name == "mock-provider"
    assert bridge.model_name == "model-from-response"
    assert bridge.last_usage == {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}
    assert bridge.stage_calls == {"taxonomy": 1}
    assert bridge.last_duration_seconds is not None


def test_bridge_rejects_bad_schema_and_unsupported_capability_without_fallback():
    model = StructuredFakeChatModel(parsed={"description": "bad", "synonyms": [], "extra": True})
    bridge = LangChainStructuredLLM(model)
    with pytest.raises(ProviderPermanentError, match="local SCE schema"):
        bridge.generate("taxonomy", {}, {}, timeout_seconds=30)
    unsupported = LangChainStructuredLLM(UnsupportedChatModel())
    with pytest.raises(ProviderPermanentError, match="does not support"):
        unsupported.generate("taxonomy", {}, {}, timeout_seconds=30)


def test_bridge_does_not_change_original_model_and_does_not_execute_raw_tool_calls():
    model = StructuredFakeChatModel()
    before = model.model_dump()
    bridge = LangChainStructuredLLM(model)
    bridge.generate("taxonomy", {"x": 1}, {}, timeout_seconds=30)
    assert model.model_dump() == before
    assert "tool_calls" not in model._messages[0].additional_kwargs
