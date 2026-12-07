---
title: SemanticEngine.sync
description: Synchronize structural and semantic metadata, optionally publishing a version.
---

# SemanticEngine.sync

**Signature:** `sync(self, publish=False, enrich=False, relations=False, recompute_relations=False, expected_baseline=None, recompile=False, fail_fast=False) -> dict`

The call discovers and diffs configured objects, then runs the requested optional stages. `publish=False` is the default and leaves the active registry pointer unchanged. Set `publish=True` to publish the resulting structural snapshot.

- `enrich=True` requests semantic enrichment.
- `relations=True` enables relationship analysis.
- `recompute_relations=True` forces relationship evidence recomputation.
- `recompile=True` requests refreshed object enrichment and activates enrichment.
- `expected_baseline` supplies the expected structural baseline for conflict-aware operation.
- `fail_fast=True` stops after the first failed stage.

**Returns:** a dictionary sync report describing stages and outcomes; the exact report keys are represented by the wheel’s `SyncReportContract`. **Failures:** source, capability, provider, storage, validation, and publication-conflict exceptions can propagate for the stage that failed. Dry-run still performs configured read/query work; it means no registry publication, not zero source access.

```python
report = engine.sync()  # offline fixture, dry-run; does not publish
```

The fixture example is in [`check_examples.py`](https://github.com/thallyssoares/semantic-context-engine/blob/main/website/check_examples.py). See [Registry](/semantic-context-engine/docs/reference/registry/) for publication concurrency behavior.
