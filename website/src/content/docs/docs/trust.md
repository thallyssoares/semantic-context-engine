---
title: Trust and operations
---

SCE 0.3.0a1 is experimental. The API and catalog format may change; verify suitability for your use before relying on its output.

## Interpret evidence

Relationship metrics describe directional join behavior. They do not certify business definitions, measure additivity, formulas or a generic safe pre-aggregation strategy. Model proposals and prose can be unverified; structured verdicts, measured evidence and valid human overrides take precedence. Review the intended grain and each measure before using a result.

The [synthetic join example](/semantic-context-engine/docs/core-concepts/#synthetic-example--target-repetition-in-join) illustrates target duplication; it is not evidence that SCE repairs a query.

## Metadata, profiling and sampling

Metadata-only compilation is the default. Aggregate profiling and value sampling are separate controls. Sampling is opt-in and requires explicitly allowed columns; configure bounds and transform or redact sensitive values before any model context. Metadata, JSON keys and approved discriminator values can themselves be sensitive.

SCE checks for direct textual echoes in persisted artifacts, but this is not a general data-loss-prevention guarantee. Provider retention, tracing, access controls and configuration remain the caller's responsibility. The retrieval scope of a runtime view is not an authorization control.

## Compatibility and integrations

Python 3.10+ and DuckDB are documented for this release. The local filesystem backend uses POSIX locking; Windows support is not claimed. Cloud storage and warehouse adapters are not included. Models are supplied by the caller through `StructuredLLM` or the optional LangChain bridge; no provider is selected implicitly.

## Validation and limitations

The offline examples use synthetic data; the [quickstart](/semantic-context-engine/docs/getting-started/) does not call a model. Provider verification described in the consumer guide is limited to mocked transport tests; it does not claim a live-provider run, production readiness or an agent-level A/B evaluation. CI runs library tests and packaging checks on Ubuntu; review the [actual runs](https://github.com/thallyssoares/semantic-context-engine/actions) for current results.

## More information

Read the [consumer guide](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md) for security, budgets, overrides and extension contracts; see the [changelog](https://github.com/thallyssoares/semantic-context-engine/blob/main/CHANGELOG.md) and [repository](https://github.com/thallyssoares/semantic-context-engine) for source and contribution information.
