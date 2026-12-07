---
title: StructuredLLM adapters
description: Explicit structured-model boundary and optional LangChain adapter.
---

# StructuredLLM adapters

**Imports:** `StructuredLLM`, `DeterministicFakeLLM`, `LangChainStructuredLLM`, `EntitySemantic`, and `append_tool_instructions` from `semantic_context_engine`.

`StructuredLLM` is the caller-supplied protocol for structured completions. `DeterministicFakeLLM(responses=None)` is a deterministic test adapter. `LangChainStructuredLLM(model, *, provider_name=None, model_name=None)` adapts a caller-provided LangChain model; install the optional LangChain extra to use it. Constructing the adapter does not authorize or configure a provider call.

`append_tool_instructions(prompt: str, *, tool_enabled: bool) -> str` adds/removes the package’s retrieval instructions based on the flag. `EntitySemantic` is the validated semantic entity model returned/consumed by the enrichment pipeline.

Errors raised by the caller model are normalized to the package provider error boundary where applicable. Keep provider credentials, retention, tracing, and consent configuration in the host application.
