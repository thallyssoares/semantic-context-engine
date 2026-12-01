"""Mocked transport tests for the optional OpenAI structured-output adapter."""

import json
import os
from types import SimpleNamespace
import pytest
from semantic_context_engine.enrichment import _generate
from semantic_context_engine.enrichment import enrich_object
from semantic_context_engine.errors import ProviderError, safe_error_label
from semantic_context_engine.openai_adapter import OpenAIStructuredLLM
from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.sources.duckdb import DuckDBSource

_LIVE_SMOKE_OPT_IN = "SCE_RUN_OPENAI_LIVE_SMOKE"


class _MockResponses:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        output = self.outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        return output


class _MockClient:
    def __init__(self, outputs):
        self.responses = _MockResponses(outputs)
        self.options = []

    def with_options(self, **kwargs):
        self.options.append(kwargs)
        return self


def _response(payload):
    return SimpleNamespace(
        output_text=json.dumps(payload),
        usage=SimpleNamespace(input_tokens=12, output_tokens=7, total_tokens=19),
    )


def test_openai_adapter_uses_no_tools_strict_schema_timeout_and_usage():
    client = _MockClient([_response({"description": "Synthetic", "synonyms": ["demo"]})])
    llm = OpenAIStructuredLLM("test-model", client=client)
    result = _generate(llm, "taxonomy", {"key": "synthetic", "columns": {"id": {}}})
    assert result == {"description": "Synthetic", "synonyms": ["demo"]}
    assert llm.request_count == 1 and llm.retry_count == 0
    assert llm.last_usage == {"input_tokens": 12, "output_tokens": 7, "total_tokens": 19}
    assert client.options == [{"timeout": 30, "max_retries": 0}]
    call = client.responses.calls[0]
    assert call["model"] == "test-model"
    assert call["store"] is False
    assert "untrusted quoted data" in call["instructions"]
    assert json.loads(call["input"]) == {"key": "synthetic", "columns": {"id": {}}}
    assert "tools" not in call
    contract = call["text"]["format"]
    assert contract["type"] == "json_schema" and contract["strict"] is True
    assert contract["schema"]["additionalProperties"] is False
    assert set(contract["schema"]["required"]) == {"description", "synonyms"}


def test_openai_adapter_does_not_retry_auth_failure_or_leak_provider_text():
    class AuthenticationError(Exception):
        pass

    client = _MockClient([AuthenticationError("sk-sensitive-marker")])
    llm = OpenAIStructuredLLM("test-model", client=client)
    with pytest.raises(ProviderError) as exc:
        _generate(llm, "taxonomy", {})
    assert "sk-sensitive-marker" not in str(exc.value)
    assert llm.request_count == 1 and llm.retry_count == 0
    assert safe_error_label(ProviderError("safe")) == "provider_failed"


def test_openai_adapter_retries_transient_transport_once_and_sanitizes_failure():
    class APITimeoutError(Exception):
        pass

    client = _MockClient([APITimeoutError("private marker"), APITimeoutError("private marker")])
    llm = OpenAIStructuredLLM("test-model", client=client)
    with pytest.raises(ProviderError, match="Structured provider failed") as exc:
        _generate(llm, "taxonomy", {})
    assert "private marker" not in str(exc.value)
    assert llm.request_count == 2 and llm.retry_count == 1


def test_openai_adapter_rejects_incomplete_response_without_retry_and_keeps_usage():
    client = _MockClient(
        [
            SimpleNamespace(
                status="incomplete",
                incomplete_details=SimpleNamespace(reason="max_output_tokens"),
                output_text='{"description":"partial"}',
                usage=SimpleNamespace(input_tokens=5, output_tokens=2, total_tokens=7),
            )
        ]
    )
    llm = OpenAIStructuredLLM("test-model", client=client)
    with pytest.raises(ProviderError, match="incomplete structured response"):
        _generate(llm, "taxonomy", {})
    assert llm.request_count == 1 and llm.retry_count == 0
    assert llm.last_response_status == "incomplete"
    assert llm.last_usage == {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}


def test_openai_adapter_runs_through_real_enrichment_stages_with_mock_transport():
    import duckdb

    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE orders(order_id INTEGER, amount DOUBLE)")
        source = DuckDBSource(connection, [{"key": "orders", "fqn": "main.orders"}])
        structural = normalize_object_metadata(source.describe("orders"))
        client = _MockClient(
            [
                _response({"description": "Orders", "synonyms": ["purchases"]}),
                _response(
                    {
                        "columns": [
                            {
                                "name": "order_id",
                                "family": "order",
                                "role": "id",
                                "description": "Order identifier",
                                "recompute_from": [],
                                "evidence": "Synthetic identity field",
                                "recompute_candidates": [],
                            },
                            {
                                "name": "amount",
                                "family": "order",
                                "role": "additive_measure",
                                "description": "Order amount",
                                "recompute_from": [],
                                "evidence": "Synthetic numeric measure",
                                "recompute_candidates": [],
                            },
                        ]
                    }
                ),
                _response({"grain": ["order_id"], "time_column": None, "limitations": []}),
            ]
        )
        adapter = OpenAIStructuredLLM("mock-model", client=client)
        entity = enrich_object(source, structural, adapter, query_budget=0)
        assert entity.description == "Orders"
        assert adapter.request_count == 3
        assert [call["text"]["format"]["name"] for call in client.responses.calls] == [
            "sce_taxonomy",
            "sce_families",
            "sce_synthesis",
        ]
        assert all("tools" not in call for call in client.responses.calls)
        assert entity.provenance["provider"] == "openai"
        assert entity.provenance["model"] == "mock-model"
    finally:
        connection.close()


def test_openai_adapter_preserves_wide_250_plus_column_context_without_truncation():
    context = {
        "key": "wide_synthetic",
        "columns": {f"column_{index:03d}": {"data_type": "INTEGER"} for index in range(251)},
    }
    client = _MockClient([_response({"description": "Wide", "synonyms": []})])
    llm = OpenAIStructuredLLM("mock-model", client=client)
    result = _generate(llm, "taxonomy", context)
    sent = json.loads(client.responses.calls[0]["input"])
    assert result["description"] == "Wide"
    assert len(sent["columns"]) == 251
    assert sent["columns"]["column_250"] == {"data_type": "INTEGER"}


def test_openai_adapter_smoke_synthetic_metadata_env_creds():
    """Explicitly opt-in live request; synthetic data only, never normal CI."""
    if os.environ.get(_LIVE_SMOKE_OPT_IN) != "1":
        pytest.skip(f"set {_LIVE_SMOKE_OPT_IN}=1 to authorize the live smoke request")
    if not os.environ.get("OPENAI_API_KEY"):
        pytest.skip("OPENAI_API_KEY is required together with explicit live smoke opt-in")
    from openai import OpenAI

    api_key = os.environ["OPENAI_API_KEY"]
    client = OpenAI(api_key=api_key, max_retries=0)
    llm = OpenAIStructuredLLM("gpt-4o-mini", client=client)
    result = _generate(
        llm,
        "taxonomy",
        {
            "key": "synthetic_sales",
            "description": "Synthetic sales data",
            "columns": {"revenue": {"data_type": "DOUBLE", "comment": "Synthetic revenue"}},
        },
    )
    assert set(result) == {"description", "synonyms"}
    assert llm.provider_name == "openai"
    assert llm.model_name == "gpt-4o-mini"


def test_openai_live_smoke_requires_separate_opt_in_even_with_api_key(monkeypatch):
    monkeypatch.delenv(_LIVE_SMOKE_OPT_IN, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-key-not-used")
    with pytest.raises(pytest.skip.Exception, match="live smoke request"):
        test_openai_adapter_smoke_synthetic_metadata_env_creds()
