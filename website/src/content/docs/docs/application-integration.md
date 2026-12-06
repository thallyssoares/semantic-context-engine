---
title: Application integration
---

Compile and publish a catalog from an allowlisted source; application consumers can then load the published catalog from storage without connecting to the source database or a model. The API and catalog format are experimental in 0.3.0a1.

## Load and query

After publication, create a read-only view with `load_view(storage, namespace, scope=None)`. Call `view.as_tool()` to obtain a callable; call the resulting tool with no arguments for the index, or with one to three object keys and optional selected columns for details. The [offline quickstart](/semantic-context-engine/docs/getting-started/#quickstart--offline-example) demonstrates publishing and reading after the source connection is closed.

```python
# Partial example: storage already contains a published catalog.
from semantic_context_engine import load_view

view = load_view(storage, "quickstart", scope=["sales"])
tool = view.as_tool()
index = tool()
detail = tool(["sales"], columns=["revenue"])
```

The tool returns a status, catalog version, override revision and data. A `fresh` result uses a loaded bundle; `stale` can serve a cached bundle if storage fails after an earlier load; `unavailable` covers cases where a usable result cannot be provided, including out-of-scope requests and payload limits. Inspect the result before using its data.

**Scope is a retrieval filter, not an access-control mechanism.** Enforce authorization in the application and storage layer.

The default serialized payload ceiling is 64 KiB. Oversized responses are reported rather than silently truncated. The default view cache TTL is 600 seconds; active snapshot and override revisions are checked on each call.

## Choose storage

`MemoryStorage` is in-process and ephemeral. `LocalStorage` uses the local filesystem for persistent artifacts and requires POSIX file locking; Ubuntu is covered by CI. Local paths and local `file://` URIs are supported. Cloud storage backends are not included in this alpha.

See [storage examples](/semantic-context-engine/docs/getting-started/#memorystorage-vs-persistent-local-storage) for prerequisites and a local filesystem example. Preserve catalog data and configure access to the storage location appropriately.

## Evidence and failure boundaries

Semantic proposals are not approvals or executable SQL. Relationship measurements describe directional join behavior; they do not establish measure additivity, business definitions or a generic safe pre-aggregation strategy. Review structured verdicts, evidence and valid human overrides before use.

Missing or unavailable storage and requests outside the view scope can produce an unavailable response. Applications should handle failures and status changes explicitly instead of assuming a catalog is always fresh.

Continue with [core concepts](/semantic-context-engine/docs/core-concepts/) or consult the [consumer guide](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md) for configuration, provider contracts and limitations.
