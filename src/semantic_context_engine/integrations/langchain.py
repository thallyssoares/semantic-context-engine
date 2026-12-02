"""Optional bridge from an application-owned LangChain chat model to SCE.

This module imports ``langchain-core`` only when the bridge is constructed.
The supplied chat model owns authentication, transport, timeout and retry
configuration; the bridge does not mutate it or promise uniform transport
timeouts across integrations.
"""

from __future__ import annotations

import json
import re
from time import perf_counter
from typing import Any, Mapping

from pydantic import ValidationError as PydanticValidationError

from semantic_context_engine.errors import ProviderDiagnosticError


def _safe_identity(value: Any) -> str | None:
    if (
        type(value) is str
        and 0 < len(value) <= 128
        and re.fullmatch(r"[A-Za-z0-9_.:/+-]+", value)
        and not re.search(
            r"(?i)(secret|token|api[_-]?key|bearer|credential|password|private[_-]?key|authorization)",
            value,
        )
        and not re.fullmatch(r"[A-Za-z0-9_-]{32,}", value)
    ):
        return value
    return None


def _http_status(exc: BaseException) -> int | None:
    value = getattr(exc, "status_code", None)
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    return None


def _contains_pydantic_validation_error(error: Any) -> bool:
    seen: set[int] = set()
    current = error
    for _ in range(5):
        if isinstance(current, PydanticValidationError):
            return True
        if current is None or id(current) in seen:
            return False
        seen.add(id(current))
        current = getattr(current, "__cause__", None)
    return False


def _provider_error(stage: str, exc: BaseException) -> ProviderDiagnosticError:
    status = _http_status(exc)
    if status in {401, 403}:
        category, code, retryable = "provider_authentication", "authentication_rejected", False
    elif status == 429:
        category, code, retryable = "rate_limited", "rate_limited", True
    elif status is not None and 400 <= status < 500:
        category, code, retryable = "provider_request_rejected", "http_4xx", False
    elif status is not None and status >= 500:
        category, code, retryable = "transport_failure", "http_5xx", True
    else:
        # A timeout class is safe to distinguish without reading the message.
        cls_name = type(exc).__name__.lower()
        if "timeout" in cls_name:
            category, code, retryable = "transport_failure", "timeout", True
        else:
            category, code, retryable = "transport_failure", "transport_error", True
    return ProviderDiagnosticError(stage, category, code, retryable=retryable, http_status=status)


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
            from langchain_core.language_models.chat_models import BaseChatModel  # type: ignore[import-not-found]
        except ImportError:
            raise ProviderDiagnosticError(
                "unknown_stage",
                "provider_configuration",
                "configuration_rejected",
                retryable=False,
            ) from None
        if not isinstance(model, BaseChatModel):
            raise TypeError("model must be an instantiated langchain_core BaseChatModel")
        self._model = model
        self.configured_provider_name = _safe_identity(provider_name)
        self.configured_model_name = _safe_identity(model_name) or _safe_identity(
            getattr(model, "model_name", None) or getattr(model, "model", None)
        )
        self.observed_provider_name: str | None = None
        self.observed_model_name: str | None = None
        self.last_finish_reason = "unknown"
        self.provider_name = self.configured_provider_name or "unknown"
        self.model_name = self.configured_model_name or "unknown"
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
            raise ProviderDiagnosticError(
                stage, "provider_configuration", "configuration_rejected", retryable=False
            )
        if timeout_seconds <= 0:
            raise ProviderDiagnosticError(
                stage, "provider_configuration", "configuration_rejected", retryable=False
            )
        try:
            runnable = self._model.with_structured_output(output_model, include_raw=True)
        except Exception:
            raise ProviderDiagnosticError(
                stage,
                "unsupported_structured_output",
                "structured_output_unsupported",
                retryable=False,
            ) from None
        from langchain_core.messages import HumanMessage, SystemMessage  # type: ignore[import-not-found]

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
            raise ProviderDiagnosticError(
                stage,
                "unsupported_structured_output",
                "structured_output_unsupported",
                retryable=False,
            ) from None
        except Exception as exc:
            self._record_duration(started)
            raise _provider_error(stage, exc) from None
        self._record_duration(started)
        if not isinstance(response, Mapping):
            raise ProviderDiagnosticError(
                stage, "structured_output_parse_failure", "response_parse_failed", retryable=False
            )
        parsing_error = response.get("parsing_error")
        parsed = response.get("parsed")
        raw = response.get("raw")
        self._collect_metadata(raw)
        finish_reason = self.last_finish_reason
        if finish_reason in {"length", "max_tokens", "max_output_tokens"}:
            raise ProviderDiagnosticError(
                stage, "incomplete_response", "response_incomplete", retryable=False
            )
        if parsed is not None and hasattr(parsed, "model_dump") and callable(parsed.model_dump):
            parsed = parsed.model_dump(mode="python")
        if parsing_error is not None:
            if _contains_pydantic_validation_error(parsing_error):
                category, code = "pydantic_schema_validation_failure", "schema_validation_failed"
            else:
                category, code = "structured_output_parse_failure", "response_parse_failed"
            raise ProviderDiagnosticError(stage, category, code, retryable=False)
        if not isinstance(parsed, Mapping):
            raise ProviderDiagnosticError(
                stage, "incomplete_response", "response_incomplete", retryable=False
            )
        try:
            validated = output_model.model_validate(dict(parsed)).model_dump(mode="python")
        except PydanticValidationError:
            raise ProviderDiagnosticError(
                stage,
                "pydantic_schema_validation_failure",
                "schema_validation_failed",
                retryable=False,
            ) from None
        except Exception:
            raise ProviderDiagnosticError(
                stage, "internal_error", "unexpected_provider_error", retryable=False
            ) from None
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
        self.observed_provider_name = None
        self.observed_model_name = None
        self.last_finish_reason = "unknown"
        if isinstance(metadata, Mapping):
            reason = metadata.get("finish_reason") or metadata.get("stop_reason")
            self.last_finish_reason = (
                reason
                if reason
                in {
                    "stop",
                    "length",
                    "max_tokens",
                    "max_output_tokens",
                    "tool_calls",
                    "content_filter",
                    "error",
                }
                else "unknown"
            )
            for key in ("model_name", "model", "provider"):
                value = metadata.get(key)
                identity = _safe_identity(value)
                if identity:
                    self.last_provider_metadata[key] = identity
            actual_provider = metadata.get("provider")
            actual_model = metadata.get("model_name") or metadata.get("model")
            self.observed_provider_name = _safe_identity(actual_provider)
            self.observed_model_name = _safe_identity(actual_model)
            if self.observed_provider_name:
                self.provider_name = self.observed_provider_name
            if self.observed_model_name:
                self.model_name = self.observed_model_name
