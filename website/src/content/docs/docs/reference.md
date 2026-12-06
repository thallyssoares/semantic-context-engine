---
title: API and configuration reference
---

Selected public interfaces for the experimental 0.3.0a1 release. Signatures and catalog formats may change. For complete contracts and constraints, see the [consumer guide](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md).

## Imports

The package root exports `SemanticEngine`, `Registry`, `MemoryStorage`, `LocalStorage`, `RuntimeView`, `load_view` and `storage_from_uri`. Import `SemanticConfig` from `semantic_context_engine.config` and `DuckDBSource` from `semantic_context_engine.sources.duckdb`.

## Engine and publication

```python
SemanticEngine(config, registry=None, source=None, llm=None, *,
               enrichment_llm=None, relations_llm=None, sample_transform=None)

engine.sync(publish=False, enrich=False, relations=False,
            recompute_relations=False, expected_baseline=None,
            recompile=False, fail_fast=False)
```

By default `sync()` is a dry run. Set `publish=True` to publish. `recompile=True` requests refreshed object enrichment and activates enrichment; supply an appropriate model when enrichment is required. `recompute_relations=True` separately requests relationship evidence recomputation. No provider is selected implicitly.

## Runtime

```python
load_view(storage, namespace, ttl_seconds=600, *,
          scope=None, payload_budget_bytes=65536)
MemoryStorage()
LocalStorage(base_dir='~/.semantic_context_engine')
```

`load_view` returns a read-only view. `view.as_tool()` returns a callable: invoke `tool()` for an index and `tool(["sales"], columns=["revenue"])` for selected details. Do not pass object or column arguments to `as_tool()`; pass them to its returned callable. See [application integration](/semantic-context-engine/docs/application-integration/) for freshness, scope and storage boundaries.

For the [offline quickstart](/semantic-context-engine/docs/getting-started/#quickstart--offline-example), the callable's index includes this observed excerpt. `catalog_version` and `override_revision` are also returned but are omitted here because their values vary by run. Existing result keys such as `chave` and `tabela` are shown as returned; they are not renamed by this documentation.

```json
{
  "status": "fresh",
  "data": [{"chave": "sales", "tabela": "main.sales", "descricao": ""}]
}
```

## Selected configuration defaults

A valid configuration explicitly provides namespace, source and storage, as well as an object allowlist. Defaults below were observed on a minimal valid 0.3.0a1 configuration; consult the consumer guide for supported fields, validation and units.

This configuration is taken from the runnable offline quickstart. `objects` selects source objects; sampling values requires its own separate, explicit per-column allowlist.

```python
config = SemanticConfig({
    "namespace": "quickstart",
    "source": {"type": "duckdb"},
    "objects": [{"key": "sales", "fqn": "main.sales"}],
    "storage": {"uri": "memory://"},
})
```

- `enrichment.query_budget_per_object=2` limits aggregate grain-check queries per object, not model calls. The hierarchy query budget per object defaults to 0; formula coverage query budget per object to 4; discriminator query budget per object to 0.
- Sampling: disabled; mode `rows`; maximum rows per object: 5; maximum values per column: 5; sampling payload limit: 8192 bytes; sampling value limit: 256 bytes; `sampling.max_queries_per_run=0`. These sampling limits are distinct from the runtime payload ceiling.
- Relations: `min_match_rate=0.5` is a fractional threshold; a good match must be strictly greater than it. The per-pair query budget is 1 and `max_pairs_per_run=50`.

Sampling returns actual values only with explicit enablement and per-column allowlisting. Provider configuration, retention and tracing remain the caller's responsibility.

## Command line

Run `semantic --help` to inspect available commands: `sync`, `inspect`, `activate` and `overrides`. Run `semantic sync --help` for supported options, including `--publish`, `--relations` and `--recompute-relations`.

## Extension contracts

A source describes allowlisted objects and supported aggregate capabilities. Storage backends must implement the documented locking, exclusive creation and compare-and-swap contract. Models are supplied by the caller through `StructuredLLM`; an optional LangChain bridge is available. See the [extension contracts](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md#extension-contracts) for details and failure boundaries.
