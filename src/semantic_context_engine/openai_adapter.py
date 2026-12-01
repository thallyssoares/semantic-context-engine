"""Optional OpenAI Responses adapter for strict structured semantic output.

The SDK is imported only when this adapter constructs its own client. Tests and
custom deployments can inject a compatible client without an SDK dependency.
No tools are sent to the model; returned text is decoded and locally validated
by the enrichment pipeline.
"""

from __future__ import annotations

import json
from importlib import import_module
from time import perf_counter
from typing import Any, Mapping

from semantic_context_engine.errors import ProviderPermanentError, ProviderTransientError


class OpenAIStructuredLLM:
    """StructuredLLM adapter using OpenAI's JSON-schema Responses interface."""

    provider_name = "openai"
    prompt_version = "sce-semantic-v1"

    def __init__(self, model_name: str, *, client: Any | None = None):
        if not isinstance(model_name, str) or not model_name.strip():
            raise ValueError("model_name must be non-empty")
        self.model_name = model_name.strip()
        if client is None:
            try:
                OpenAI = import_module("openai").OpenAI
            except ImportError:
                raise ProviderPermanentError(
                    "Install the optional semantic-context-engine[openai] extra"
                ) from None
            try:
                client = OpenAI(max_retries=0)
            except Exception:
                raise ProviderPermanentError("OpenAI client configuration failed") from None
        self._client = client
        self.request_count = 0
        self.retry_count = 0
        self.last_usage: dict[str, int] = {}
        self.usage_totals: dict[str, int] = {}
        self.last_duration_seconds: float | None = None
        self.total_duration_seconds = 0.0
        self.last_response_status: str | None = None

    def generate(
        self,
        stage: str,
        context: Mapping[str, Any],
        schema: Mapping[str, Any],
        *,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        if not isinstance(stage, str) or not stage:
            raise ValueError("stage must be non-empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        request_context = {
            key: value
            for key, value in context.items()
            if key not in {"system_prompt", "prompt_version"}
        }
        instructions = context.get("system_prompt", "Return only the requested structured output.")
        if not isinstance(instructions, str):
            raise ValueError("system prompt must be text")
        output_schema = _strict_schema(dict(schema))
        name = "sce_" + "".join(char if char.isalnum() else "_" for char in stage.lower())[:48]
        self.request_count += 1
        started = perf_counter()
        try:
            client = self._client.with_options(timeout=timeout_seconds, max_retries=0)
            response = client.responses.create(
                model=self.model_name,
                instructions=instructions,
                input=json.dumps(request_context, ensure_ascii=False, separators=(",", ":")),
                # Responses are not needed for later retrieval; the API otherwise
                # stores them by default. This is a minimization setting, not a
                # promise that provider-side abuse monitoring has zero retention.
                store=False,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": name,
                        "strict": True,
                        "schema": output_schema,
                    }
                },
            )
        except Exception as exc:
            self.last_duration_seconds = perf_counter() - started
            self.total_duration_seconds += self.last_duration_seconds
            error_name = type(exc).__name__
            if error_name in {
                "AuthenticationError",
                "PermissionDeniedError",
                "BadRequestError",
                "NotFoundError",
                "UnprocessableEntityError",
            }:
                raise ProviderPermanentError("OpenAI rejected the request or credentials") from None
            status_code = getattr(exc, "status_code", None)
            if isinstance(status_code, int) and 400 <= status_code < 500 and status_code != 429:
                raise ProviderPermanentError("OpenAI rejected the structured request") from None
            raise ProviderTransientError("OpenAI transport or service request failed") from None
        self.last_duration_seconds = perf_counter() - started
        self.total_duration_seconds += self.last_duration_seconds
        self.last_usage = _usage_counts(getattr(response, "usage", None))
        status = getattr(response, "status", None)
        self.last_response_status = status if isinstance(status, str) else None
        for key, value in self.last_usage.items():
            self.usage_totals[key] = self.usage_totals.get(key, 0) + value
        if status == "incomplete":
            raise ProviderPermanentError("OpenAI returned an incomplete structured response")
        if status in {"failed", "cancelled"}:
            raise ProviderPermanentError("OpenAI did not complete the structured response")
        output_text = getattr(response, "output_text", None)
        if not isinstance(output_text, str) or not output_text:
            raise ProviderPermanentError("OpenAI response did not contain structured output")
        try:
            result = json.loads(output_text)
        except json.JSONDecodeError:
            raise ProviderPermanentError("OpenAI response was not valid JSON") from None
        if not isinstance(result, dict):
            raise ProviderPermanentError("OpenAI structured output must be a JSON object")
        return result


def _strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize nested object schemas to the provider's strict JSON subset."""
    if schema.get("type") == "object":
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            raise ValueError("JSON schema properties must be an object")
        schema["properties"] = {
            key: _strict_schema(value) if isinstance(value, dict) else value
            for key, value in properties.items()
        }
        schema["required"] = list(properties)
        schema["additionalProperties"] = False
    for key, value in list(schema.items()):
        if key in {"properties", "required"}:
            continue
        if isinstance(value, dict):
            schema[key] = _strict_schema(value)
        elif isinstance(value, list):
            schema[key] = [
                _strict_schema(item) if isinstance(item, dict) else item for item in value
            ]
    return schema


def _usage_counts(usage: Any) -> dict[str, int]:
    if usage is None:
        return {}
    result = {}
    for field in ("input_tokens", "output_tokens", "total_tokens"):
        value = getattr(usage, field, None)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[field] = value
    return result
