---
title: Python Reference
description: Stable API and CLI reference for semantic-context-engine 0.3.0a1.
---

# Python Reference

This reference documents selected public interfaces from the published `semantic-context-engine==0.3.0a1` wheel. The wheel is the authority for signatures and behavior; this is not a claim of exhaustive coverage of every exported symbol.

Use the [Consumer Guide](/semantic-context-engine/docs/consumer-guide-index/) for end-to-end integration, policy, storage, and configuration guidance. Examples here use synthetic DuckDB data and run offline unless explicitly stated. No provider is selected or contacted implicitly.

## Compatibility sections

These section links preserve the fragment URLs from the earlier API reference:

- [Imports](#imports)
- [Engine and publication](#engine-and-publication)
- [Runtime](#runtime)
- [Selected configuration defaults](#selected-configuration-defaults)
- [Command line](#command-line)
- [Extension contracts](#extension-contracts)

## Imports

The package root exports the engine, registry, built-in storage, runtime view, and selected domain contracts. `SemanticConfig` and `load_config` are imported from `semantic_context_engine.config`; `DuckDBSource` is imported from `semantic_context_engine.sources.duckdb`.

- [SemanticEngine](/semantic-context-engine/docs/reference/semantic-engine/)
- [Registry](/semantic-context-engine/docs/reference/registry/)
- [MemoryStorage and LocalStorage](/semantic-context-engine/docs/reference/storage/)
- [RuntimeView](/semantic-context-engine/docs/reference/runtime-view/)
- [load_view](/semantic-context-engine/docs/reference/load-view/)
- [storage_from_uri](/semantic-context-engine/docs/reference/storage-from-uri/)
- [Configuration imports](/semantic-context-engine/docs/reference/configuration/)
- [DuckDBSource](/semantic-context-engine/docs/reference/duckdb-source/)

## Engine and publication

By default, [`SemanticEngine.sync()`](/semantic-context-engine/docs/reference/semantic-engine-sync/) does a dry run. `publish=True` opts into publishing. `recompile=True` requests refreshed object enrichment and activates enrichment; `recompute_relations=True` separately forces relationship evidence recomputation. No provider is selected implicitly.

## Runtime

[`load_view`](/semantic-context-engine/docs/reference/load-view/) opens stored catalog state without a source or model connection. [`RuntimeView`](/semantic-context-engine/docs/reference/runtime-view/) exposes the direct [index()](/semantic-context-engine/docs/reference/runtime-view-index/), [detail()](/semantic-context-engine/docs/reference/runtime-view-detail/), and [as_tool()](/semantic-context-engine/docs/reference/runtime-view-as-tool/) APIs.

## Selected configuration defaults

These are the defaults recorded in the previous 0.3.0a1 reference for a minimal valid configuration; they are reproduced here without expanding the claim to every configuration field. Full descriptions and units are on the [configuration page](/semantic-context-engine/docs/reference/configuration/).

- `enrichment.query_budget_per_object=2`; hierarchy query budget per object `0`; formula coverage query budget per object `4`; discriminator query budget per object `0`.
- Sampling defaults: disabled; mode `rows`; maximum rows per object `5`; maximum values per column `5`; payload limit `8192` bytes; value limit `256` bytes; `sampling.max_queries_per_run=0`.
- Relations: `min_match_rate=0.5` (a good match must be strictly greater than this fractional threshold); per-pair query budget `1`; `max_pairs_per_run=50`.

Sampling returns actual values only with explicit enablement and per-column allowlisting. Provider configuration, retention, and tracing remain the caller’s responsibility.

## Command line

The installed `semantic` command has `sync`, `inspect`, `activate`, and `overrides` groups. See the [CLI overview](/semantic-context-engine/docs/reference/cli/) and individual pages for [`sync`](/semantic-context-engine/docs/reference/cli-sync/), [`inspect`](/semantic-context-engine/docs/reference/cli-inspect/), [`activate`](/semantic-context-engine/docs/reference/cli-activate/), and [`overrides pull` / `push`](/semantic-context-engine/docs/reference/cli-overrides/).

## Extension contracts

A source describes allowlisted objects and declares supported aggregate capabilities. Storage backends implement locking, exclusive creation, and compare-and-swap behavior. Models are supplied by the caller through `StructuredLLM`; the optional LangChain bridge is available separately.

- [Source capabilities](/semantic-context-engine/docs/reference/source-capabilities/)
- [DuckDBSource](/semantic-context-engine/docs/reference/duckdb-source/)
- [Storage backends](/semantic-context-engine/docs/reference/storage/)
- [StructuredLLM adapters](/semantic-context-engine/docs/reference/structured-llm/)
- [Snapshot and metadata contracts](/semantic-context-engine/docs/reference/contracts/)
- [Errors](/semantic-context-engine/docs/reference/errors/)
- [Other public exports and coverage limits](/semantic-context-engine/docs/reference/exports/)

The full backend and failure-boundary requirements are in the [Consumer Guide](/semantic-context-engine/docs/consumer-guide-index/).

All query text and sample identifiers in this reference are synthetic. The website’s `check_examples.py` harness runs the Getting Started fixture, quickstart, and persistent examples against the published wheel. The two RuntimeView method calls are also asserted there; the remaining reference snippets are signature and usage illustrations, not claimed as executed by that harness.
