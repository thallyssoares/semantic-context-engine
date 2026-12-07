---
title: Registry
description: Read, validate, and publish versioned structural and semantic state.
---

# Registry

**Import:** `from semantic_context_engine import Registry`

```python
Registry(storage: StorageProtocol, namespace: str = "demo")
```

Registry methods read the active pointer, snapshots, semantic data, and overrides. `publish(structural_snapshot, semantic_data=None, expected_pointer=..., expected_override_revision=None) -> dict` stores a version and updates the pointer under the backend’s compare-and-swap contract. `activate_version(version) -> StructuralSnapshot` moves the active pointer to an existing version. Override methods load, validate, and save explicit review overrides.

When expected pointer or override revision preconditions do not match, publication raises `PublicationConflictError`; invalid content may raise snapshot/validation errors. Storage backend errors propagate. `MemoryStorage` and `LocalStorage` are the built-in adapters; see [storage](/semantic-context-engine/docs/reference/storage/).

```python
registry = Registry(MemoryStorage(), namespace="demo")
```

This snippet constructs a registry without publishing or changing state. For complete storage concurrency and override contracts, use the [Consumer Guide](/semantic-context-engine/docs/consumer-guide-index/).
