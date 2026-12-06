---
title: Practical guides
---

These workflows describe the experimental 0.3.0a1 API. Start with the [tested offline quickstart](/semantic-context-engine/docs/getting-started/); adapt object names and storage to your environment.

## Configure DuckDB

Declare an explicit allowlist in `objects` with a logical `key` and database `fqn` for each object. Configure namespace, source and storage; pass a DuckDB connection to `DuckDBSource`. The caller owns and closes that connection. The reference adapter restricts metadata and aggregate checks to configured objects. This allowlist is not an ACL; enforce permissions through the connection and the consumer's configuration.

The [quickstart](/semantic-context-engine/docs/getting-started/#quickstart--offline-example) provides a complete in-memory example. The [storage example](/semantic-context-engine/docs/getting-started/#memorystorage-vs-persistent-local-storage) describes its existing-file prerequisites.

## Bring your own model

Supply an implementation of the provider-neutral `StructuredLLM` contract to `llm`, or choose separate implementations with `enrichment_llm` and `relations_llm`. No provider is selected implicitly. For LangChain, install the optional extra and wrap an already configured `BaseChatModel` in `LangChainStructuredLLM`.

The caller chooses the provider, credentials, transport, timeout and retry configuration. Structured responses are validated locally; unsupported or invalid output does not silently fall back to text generation. The [consumer guide](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md#extension-contracts) contains illustrative adapter examples; they are not claims of a live-provider test.

For example, the following fragment shows how to wrap a model that the application has already instantiated. It is illustrative: `config`, `source` and `model` must be supplied by the caller, including a separately installed provider SDK when applicable. It is not a standalone example and no provider request is made by importing the bridge.

```python
from semantic_context_engine import SemanticEngine
from semantic_context_engine.integrations.langchain import LangChainStructuredLLM

bridge = LangChainStructuredLLM(model)
engine = SemanticEngine(config=config, source=source, llm=bridge)
```

## Review and apply overrides

Human overrides can express approved changes to object and relationship metadata. Override documents are validated before being saved; a forbidden relationship requires a reason. The CLI exposes `semantic overrides pull FILE` and `semantic overrides push FILE`. Inspect `semantic overrides --help` and back up your existing data before making changes.

The following is a synthetic file/storage example, independently tested with 0.3.0a1. Work in a new empty directory and create `semantic.yaml`, replacing the storage URI with an **absolute path to a new directory**. The `fake` source here exercises only override storage; it is not a DuckDB example.

```yaml
namespace: docs_demo
source:
  type: fake
storage:
  uri: /absolute/path/to/new/catalog
objects:
  - key: sales
    fqn: main.sales
```

Create `overrides.yaml`:

```yaml
schema_version: 1
objects:
  sales:
    role: fact
    description: Synthetic demo sales object reviewed by a person
    grain:
      - order_id
    columns:
      revenue:
        role: additive_measure
        description: Synthetic amount captured for the order
relationships: []
reviewer: docs-offline-example
```

From that directory, run the following; these commands write to the configured catalog and the output file, so use new paths and preserve existing data:

```bash
python -m semantic_context_engine.cli overrides push overrides.yaml
python -m semantic_context_engine.cli overrides pull roundtrip.yaml
```

The tested 0.3.0a1 CLI printed `Overrides aplicados.` and `Overrides exportados.` respectively, and the exported YAML was semantically equal to the submitted document. An unknown field was rejected with `validation_failed` without replacing the valid override. Output formatting and indentation can differ.

**Known limitation:** in the tested 0.3.0a1 configuration, using `source.type: duckdb` with these CLI override commands failed with `configuration_or_backend_unavailable`; the CLI constructs the engine without injecting a DuckDB connection. The synthetic `fake` example above does not establish support for that configuration. Consult the [consumer guide](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md) and CLI help for the full override contract.

## Refresh incremental evidence

`sync()` defaults to a dry run. Unchanged syncs can reuse previous enrichment and do not automatically detect source-data changes that leave metadata fingerprints unchanged. `recompile=True` requests object-level semantic refresh and activates enrichment; configure a suitable model for that work. `recompute_relations=True` separately requests new relationship metrics. Use `publish=True` when you intend to publish.

These are Python API options. The CLI exposes `--publish`, `--relations` and `--recompute-relations`; check `semantic sync --help` for its supported options.

## Control profiling and sampling

Aggregate profiling and value sampling are separate, opt-in controls. Sampling requires explicit enablement and an object/column allowlist. It can return real values; configure limits and apply a `sample_transform` where appropriate before values enter model context.

Direct-echo checks do not provide general data-loss prevention. Metadata and approved discriminator values can themselves be sensitive. Review the [trust guidance](/semantic-context-engine/docs/trust/#metadata-profiling-and-sampling) and provider retention and tracing policies before enabling sampling.

For detailed contracts and defaults, see the [reference](/semantic-context-engine/docs/reference/) and [consumer guide](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md).
