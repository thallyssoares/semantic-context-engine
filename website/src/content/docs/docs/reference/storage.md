---
title: MemoryStorage and LocalStorage
description: Built-in storage backend constructors.
---

# MemoryStorage and LocalStorage

**Imports:** `from semantic_context_engine import MemoryStorage, LocalStorage`

```python
MemoryStorage()
LocalStorage(base_dir: str = "~/.semantic_context_engine")
```

`MemoryStorage` keeps registry state in process memory and is useful for examples/tests. `LocalStorage` persists state beneath the supplied base directory (default `~/.semantic_context_engine`). Neither backend is a shared multi-host database. The persistent backend’s safety relies on the documented filesystem locking and atomic update behavior; choose a backend appropriate to the deployment filesystem.

```python
storage = MemoryStorage()
```

See [`storage_from_uri`](/semantic-context-engine/docs/reference/storage-from-uri/) for URI selection and the [Consumer Guide](/semantic-context-engine/docs/consumer-guide-index/) for backend contracts.
