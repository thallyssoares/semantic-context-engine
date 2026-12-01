"""Optional bridge from an application-owned LangChain chat model to SCE.

This module imports ``langchain-core`` only when the bridge is constructed.
The supplied chat model owns authentication, transport, timeout and retry
configuration; the bridge does not mutate it or promise uniform transport
timeouts across integrations.
"""

from __future__ import annotations

import json
from time import perf_counter
from typing import Any, Mapping

from semantic_context_engine.errors import ProviderPermanentError, ProviderTransientError


class LangChainStructuredLLM:
    """Use ``BaseChatModel.with_structured_output`` with SCE's Pydantic schemas."""

    prompt_version = "sce-semantic-v1"

    def __init__(
        self,
        model: Any,
        *,
        provider_name: str | None = None,
        model_name: str | None = None,
    ) -> None:
        try:
            from langchain_core.language_models.chat_models import BaseChatModel
        except ImportError:
            raise ProviderPermanentError(
                "Install semantic-context-engine[langchain] to use the LangChain bridge"
            ) from None
        if not isinstance(model, BaseChatModel):
            raise TypeError("model must be an instantiated langchain_core BaseChatModel")
        self._model = model
        self.provider_name = provider_name or type(model).__module__.split(".", 1)[0]
        detected_name = getattr(model, "model_name", None) or getattr(model, "model", None)
        self.model_name = model_name or (
            detected_name if isinstance(detected_name, str) else "unknown"
        )
        self.request_count = 0
        self.retry_count = 0
        self.usage_totals: dict[str, int] = {}
        self.last_usage: dict[str, int] = {}
        self.last_duration_seconds: float | None = None
        self.total_duration_seconds = 0.0
        self.stage_calls: dict[str, int] = {}
        self.last_provider_metadata: dict[str, str] = {}

    def generate(
        self,
        stage: str,
        context: Mapping[str, Any],
        schema: Mapping[str, Any],
        *,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        del schema  # The canonical Pydantic schema below owns validation/encoding.
        from semantic_context_engine.enrichment import _STAGE_MODELS

        output_model = _STAGE_MODELS.get(stage)
        if output_model is None:
            raise ProviderPermanentError("No SCE structured-output schema exists for this stage")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        try:
            runnable = self._model.with_structured_output(output_model, include_raw=True)
        except (NotImplementedError, AttributeError, TypeError):
            raise ProviderPermanentError(
                "The supplied LangChain model does not support SCE structured output"
            ) from None
        from langchain_core.messages import HumanMessage, SystemMessage

        system_prompt = context.get("system_prompt")
        payload = {key: value for key, value in context.items() if key not in {"system_prompt"}}
        if not isinstance(system_prompt, str):
            system_prompt = "Return only the requested SCE structured output."
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(
                content=json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
            ),
        ]
        self.request_count += 1
        self.stage_calls[stage] = self.stage_calls.get(stage, 0) + 1
        started = perf_counter()
        try:
            response = runnable.invoke(messages)
        except (NotImplementedError, AttributeError, TypeError):
            self._record_duration(started)
            raise ProviderPermanentError(
                "The supplied LangChain model does not support SCE structured output"
            ) from None
        except Exception as exc:
            self._record_duration(started)
            # Provider-specific authentication/request failures are terminal;
            # transport retry policy otherwise remains caller-owned.
            status = getattr(exc, "status_code", None)
            if status in {400, 401, 403, 404, 422}:
                raise ProviderPermanentError(
                    "LangChain provider rejected the request or credentials"
                ) from None
            raise ProviderTransientError("LangChain model invocation failed") from None
        self._record_duration(started)
        if not isinstance(response, Mapping):
            raise ProviderPermanentError("LangChain structured output response was malformed")
        parsing_error = response.get("parsing_error")
        parsed = response.get("parsed")
        raw = response.get("raw")
        if parsed is not None and hasattr(parsed, "model_dump") and callable(parsed.model_dump):
            parsed = parsed.model_dump(mode="python")
        if parsing_error is not None or not isinstance(parsed, Mapping):
            raise ProviderPermanentError(
                "LangChain returned incomplete or invalid structured output"
            )
        try:
            validated = output_model.model_validate(dict(parsed)).model_dump(mode="python")
        except Exception:
            raise ProviderPermanentError(
                "LangChain output failed local SCE schema validation"
            ) from None
        self._collect_metadata(raw)
        return validated

    def _record_duration(self, started: float) -> None:
        from time import perf_counter

        self.last_duration_seconds = perf_counter() - started
        self.total_duration_seconds += self.last_duration_seconds

    def _collect_metadata(self, raw: Any) -> None:
        usage = getattr(raw, "usage_metadata", None)
        if not isinstance(usage, Mapping):
            metadata = getattr(raw, "response_metadata", {})
            usage = metadata.get("token_usage", {}) if isinstance(metadata, Mapping) else {}
        self.last_usage = {}
        if isinstance(usage, Mapping):
            for dest, keys in {
                "input_tokens": ("input_tokens", "prompt_tokens"),
                "output_tokens": ("output_tokens", "completion_tokens"),
                "total_tokens": ("total_tokens",),
            }.items():
                value = next((usage.get(key) for key in keys if key in usage), None)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    self.last_usage[dest] = value
                    self.usage_totals[dest] = self.usage_totals.get(dest, 0) + value
        metadata = getattr(raw, "response_metadata", {})
        self.last_provider_metadata = {}
        if isinstance(metadata, Mapping):
            for key in ("model_name", "model", "provider"):
                value = metadata.get(key)
                if isinstance(value, str) and value:
                    self.last_provider_metadata[key] = value[:128]
            actual_provider = metadata.get("provider")
            actual_model = metadata.get("model_name") or metadata.get("model")
            if isinstance(actual_provider, str) and actual_provider.strip():
                self.provider_name = actual_provider.strip()[:128]
            if isinstance(actual_model, str) and actual_model.strip():
                self.model_name = actual_model.strip()[:128]
