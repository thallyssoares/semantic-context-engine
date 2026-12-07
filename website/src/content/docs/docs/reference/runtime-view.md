---
title: RuntimeView
description: Read-only index and detail retrieval over stored catalog state.
---

# RuntimeView

**Constructor:** `RuntimeView(storage, namespace: str, ttl_seconds: int = 600, *, scope=None, payload_budget_bytes: int = 65536)`

A view reads the active catalog and overrides from storage. It never uses the source connector or enrichment provider. `scope` is a retrieval hint and must not be used to enforce access control. The payload budget bounds returned serialized data.

## index()

`index(self)` returns a compact list of catalog entries, or an unavailable mapping. See the [RuntimeView.index reference](/semantic-context-engine/docs/reference/runtime-view-index/) for its exact fields and behavior.

## detail(objects, columns=None)

`detail(self, objects, columns=None)` accepts one to three object keys and may restrict returned columns. Invalid or unavailable requests return a mapping with `disponivel: false` and `motivo`. See the [RuntimeView.detail reference](/semantic-context-engine/docs/reference/runtime-view-detail/) for full parameters, return fields, and examples.

For the callable adapter, see [`RuntimeView.as_tool`](/semantic-context-engine/docs/reference/runtime-view-as-tool/).
