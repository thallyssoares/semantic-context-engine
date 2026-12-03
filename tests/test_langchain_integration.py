import pytest
from pydantic import ValidationError as PydanticValidationError

pytest.importorskip("langchain_core")
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import PrivateAttr

from semantic_context_engine.enrichment import TaxonomyOutput
from semantic_context_engine.errors import ProviderDiagnosticError
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.engine import SemanticEngine
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.fake import FakeSource
from semantic_context_engine.storage import MemoryStorage
from semantic_context_engine.integrations.langchain import LangChainStructuredLLM

pytest.importorskip("langchain_core")


class StructuredFakeChatModel(BaseChatModel):
    _parsed: dict = PrivateAttr()
    _include_raw: bool = PrivateAttr(default=False)
    _schema: object = PrivateAttr(default=None)
    _messages: list = PrivateAttr(default_factory=list)
    _finish_reason: str = PrivateAttr(default="stop")
    _parsing_error: object = PrivateAttr(default=None)

    def __init__(self, parsed=None, *, finish_reason="stop", parsing_error=None, **kwargs):
        super().__init__(**kwargs)
        self._parsed = parsed or {"description": "Synthetic campaign", "synonyms": []}
        self._finish_reason = finish_reason
        self._parsing_error = parsing_error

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
                    "finish_reason": self._finish_reason,
                },
            )
            return {"raw": raw, "parsed": self._parsed, "parsing_error": self._parsing_error}

        return RunnableLambda(invoke)


class UnsupportedChatModel(StructuredFakeChatModel):
    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        raise NotImplementedError


class SemanticFailureChatModel(StructuredFakeChatModel):
    _invocations: int = PrivateAttr(default=0)

    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        assert schema.__name__ == "TaxonomyOutput"

        def invoke(messages):
            self._invocations += 1
            self._messages = messages
            raw = AIMessage(
                content="",
                response_metadata={"finish_reason": "stop", "provider": "mock"},
            )
            return {
                "raw": raw,
                "parsed": {"description": "", "synonyms": []},
                "parsing_error": None,
            }

        return RunnableLambda(invoke)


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
    with pytest.raises(ProviderDiagnosticError) as malformed:
        bridge.generate("taxonomy", {}, {}, timeout_seconds=30)
    assert malformed.value.category == "pydantic_schema_validation_failure"
    assert malformed.value.code == "schema_validation_failed"
    unsupported = LangChainStructuredLLM(UnsupportedChatModel())
    with pytest.raises(ProviderDiagnosticError) as unsupported_error:
        unsupported.generate("taxonomy", {}, {}, timeout_seconds=30)
    assert unsupported_error.value.category == "unsupported_structured_output"


def test_bridge_classifies_incomplete_response_without_exposing_raw_values():
    bridge = LangChainStructuredLLM(StructuredFakeChatModel(finish_reason="length"))
    with pytest.raises(ProviderDiagnosticError) as raised:
        bridge.generate("taxonomy", {}, {}, timeout_seconds=30)
    assert raised.value.category == "incomplete_response"
    assert raised.value.code == "response_incomplete"


def test_bridge_classifies_pydantic_parser_error_from_exception_type_only():
    with pytest.raises(PydanticValidationError) as pydantic_error:
        TaxonomyOutput.model_validate({"description": "valid", "extra": "credential=secret"})
    bridge = LangChainStructuredLLM(StructuredFakeChatModel(parsing_error=pydantic_error.value))
    with pytest.raises(ProviderDiagnosticError) as raised:
        bridge.generate("taxonomy", {}, {}, timeout_seconds=30)
    assert raised.value.category == "pydantic_schema_validation_failure"
    assert raised.value.code == "schema_validation_failed"
    assert "credential=secret" not in repr(raised.value.to_diagnostic("object"))


@pytest.mark.parametrize(
    ("status", "category", "code", "retryable"),
    [
        (401, "provider_authentication", "authentication_rejected", False),
        (429, "rate_limited", "rate_limited", True),
        (503, "transport_failure", "http_5xx", True),
    ],
)
def test_bridge_classifies_http_status_from_exception_without_its_text(
    status, category, code, retryable
):
    class HttpError(Exception):
        def __init__(self):
            self.status_code = status

        def __str__(self):
            return "credential=synthetic-secret"

    class HttpErrorChatModel(StructuredFakeChatModel):
        def with_structured_output(self, schema, *, include_raw=False, **kwargs):
            return RunnableLambda(lambda messages: (_ for _ in ()).throw(HttpError()))

    bridge = LangChainStructuredLLM(HttpErrorChatModel())
    with pytest.raises(ProviderDiagnosticError) as raised:
        bridge.generate("taxonomy", {}, {}, timeout_seconds=30)
    assert (raised.value.category, raised.value.code, raised.value.retryable) == (
        category,
        code,
        retryable,
    )
    assert raised.value.http_status == status
    assert "synthetic-secret" not in str(raised.value)
    assert "synthetic-secret" not in repr(raised.value.to_diagnostic("object"))


def test_bridge_fail_fast_runs_through_engine_without_publish_or_later_calls():
    storage = MemoryStorage()
    config = SemanticConfig(
        {
            "namespace": "bridge-fail-fast",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [
                {"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"},
                {"key": "lojas", "fqn": "DEMO.GOLD.VW_LOJAS"},
            ],
        }
    )
    registry = Registry(storage, config.namespace)
    engine = SemanticEngine(config, registry=registry, source=FakeSource())
    initial = engine.sync(publish=True)
    model = SemanticFailureChatModel()
    engine.enrichment_llm = LangChainStructuredLLM(model)
    keys_before = storage.list()
    pointer_before = storage.read_text(f"{config.namespace}/active.json")

    report = engine.sync(publish=True, enrich=True, fail_fast=True)

    assert initial["status"] == "published"
    assert report["status"] == "failed"
    assert model._invocations == 1
    assert len(report["enrichment_diagnostics"]) == 1
    diag = report["enrichment_diagnostics"][0]
    assert (diag["category"], diag["code"]) == ("semantic_validation", "empty_taxonomy_description")
    assert diag["telemetry"]["adapter_invocation_count"] == 1
    assert diag["telemetry"]["configured_provider_identity"] == "unknown"
    assert diag["telemetry"]["observed_provider_identity"] == "mock"
    assert report["semantic_execution"]["fail_fast"] is True
    assert storage.list() == keys_before
    assert storage.read_text(f"{config.namespace}/active.json") == pointer_before
    assert registry.load_semantic() == {}
    assert "allowlisted data object" in model._messages[0].content


def test_bridge_does_not_change_original_model_and_does_not_execute_raw_tool_calls():
    model = StructuredFakeChatModel()
    before = model.model_dump()
    bridge = LangChainStructuredLLM(model)
    bridge.generate("taxonomy", {"x": 1}, {}, timeout_seconds=30)
    assert model.model_dump() == before
    assert "tool_calls" not in model._messages[0].additional_kwargs
