---
title: SemanticEngine
description: Construct the 0.3.0a1 engine from validated configuration and explicit dependencies.
---

# SemanticEngine

**Import:** `from semantic_context_engine import SemanticEngine`

```python
SemanticEngine(config, registry=None, source=None, llm=None, *,
               enrichment_llm=None, relations_llm=None, sample_transform=None)
```

`config` is a `SemanticConfig`. Optional registry, source, and structured-model dependencies can be injected by the caller. `enrichment_llm` separates enrichment from the legacy `llm` argument; `relations_llm` may be a structured model, `None`, or `False`. `sample_transform` receives the object/column sample values at the configured transformation boundary. No provider is selected implicitly.

The constructor does not start synchronization. Call [`sync()`](/semantic-context-engine/docs/reference/semantic-engine-sync/) explicitly. For a minimal offline engine setup, follow the runnable quickstart in the [Consumer Guide](/semantic-context-engine/docs/consumer-guide-index/).

**Raises:** configuration and dependency failures are reported through the public configuration, source, storage, or provider error families when the corresponding operation uses them. Constructor-level failure details depend on the invalid argument.
