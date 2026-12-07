---
title: Examples
description: Runnable offline and storage examples for semantic-context-engine 0.3.0a1.
---

These examples document the released `semantic-context-engine` 0.3.0a1 package. The offline quickstart and persistent-storage example use the existing getting-started guide; the model and override examples link to their existing guides so there is one maintained copy of each example.

Install the package and DuckDB extra used by the runnable source examples:

```bash
pip install 'semantic-context-engine[duckdb]==0.3.0a1'
```

## Offline quickstart

Install the DuckDB extra and run the complete synthetic, in-memory quickstart. It needs no provider account or network connection and prints `published fresh`.

[Open the complete quickstart and prerequisites](/semantic-context-engine/docs/getting-started/#quickstart--offline-example).

## Persistent local storage

This example expects an existing read-only DuckDB file with a `main.sales` table and writes a catalog to the configured local directory. Review the prerequisites before running it.

[Open the persistent-storage example](/semantic-context-engine/docs/getting-started/#memorystorage-vs-persistent-local-storage).

## Human overrides

The guide includes a synthetic override file and tested CLI round trip. It uses a new empty directory and an absolute storage path; its `fake` source demonstrates override storage only, not a DuckDB source.

[Review and apply overrides](/semantic-context-engine/docs/guides/#review-and-apply-overrides).

## Bring your own model

The guide's code fragment is illustrative, not standalone. The caller supplies `config`, `source`, an instantiated `model`, and any required provider SDK and configuration; importing the bridge does not make a provider request.

[Read the model integration fragment and caller requirements](/semantic-context-engine/docs/guides/#bring-your-own-model).
