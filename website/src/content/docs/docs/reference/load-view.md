---
title: load_view
description: Open a read-only runtime view from a storage backend and namespace.
---

# load_view

**Import:** `from semantic_context_engine import load_view`

```python
load_view(storage, namespace: str, ttl_seconds: int = 600, *,
          scope=None, payload_budget_bytes: int = 65536) -> RuntimeView
```

The function reads already-published registry state from `storage`; it does not connect to a source warehouse or call an LLM. `ttl_seconds` controls freshness caching. `scope` narrows retrieval results as a relevance hint, not as an authorization boundary. `payload_budget_bytes` caps serialized retrieval payload size.

```python
from semantic_context_engine import MemoryStorage, load_view
view = load_view(MemoryStorage(), "demo")
```

The empty-storage example yields an unavailable result rather than creating a catalog. Retrieval outcomes expose `status` (`fresh`, `stale`, or `unavailable`) and the data envelope. A payload that exceeds the limit is reported with `payload_budget_exceeded`. See [`RuntimeView`](/semantic-context-engine/docs/reference/runtime-view/).
