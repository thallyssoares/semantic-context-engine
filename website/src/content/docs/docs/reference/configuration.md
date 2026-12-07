---
title: SemanticConfig and load_config
description: Load and validate engine configuration from Python or a file.
---

# SemanticConfig and load_config

**Imports:** `from semantic_context_engine.config import SemanticConfig, load_config`

```python
SemanticConfig(raw: dict)
load_config(config_path: str) -> SemanticConfig
```

`SemanticConfig` validates a Python mapping. `load_config` reads a configuration file and returns the same typed configuration. A usable configuration explicitly supplies a namespace, source, storage, and a non-empty object allowlist. Supported source, storage, sampling, enrichment, and relationship settings are documented in the [Consumer Guide](/semantic-context-engine/docs/consumer-guide-index/).

```python
from semantic_context_engine.config import SemanticConfig
config = SemanticConfig({
    "namespace": "demo",
    "source": {"type": "duckdb"},
    "objects": [{"key": "sales", "fqn": "main.sales"}],
    "storage": {"uri": "memory://"},
})
```

Validation failures raise `ConfigurationError` (a `SemanticContextError`). The mapping above is a synthetic offline fixture and is accepted by the published wheel’s quickstart example.


## Selected 0.3.0a1 defaults

The earlier API reference recorded these values from a minimal valid configuration; they are retained here for compatibility and are not an exhaustive configuration schema:

- `enrichment.query_budget_per_object=2` limits aggregate grain-check queries per object, not model calls. The hierarchy query budget per object defaults to `0`; formula coverage query budget per object to `4`; discriminator query budget per object to `0`.
- Sampling defaults to disabled, mode `rows`, maximum rows per object `5`, maximum values per column `5`, payload limit `8192` bytes, value limit `256` bytes, and `sampling.max_queries_per_run=0`. These limits are distinct from the runtime payload ceiling.
- Relations use `min_match_rate=0.5` as a fractional threshold; a good match must be strictly greater than it. The per-pair query budget is `1`, and `max_pairs_per_run=50`.

Sampling returns actual values only with explicit enablement and per-column allowlisting. Provider configuration, retention, and tracing remain the caller’s responsibility.
