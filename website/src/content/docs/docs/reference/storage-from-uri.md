---
title: storage_from_uri
description: Select a storage backend from a configured URI.
---

# storage_from_uri

**Import:** `from semantic_context_engine import storage_from_uri`

```python
storage_from_uri(uri: str) -> StorageProtocol
```

The function maps a supported storage URI to a backend implementing `StorageProtocol`; `memory://` selects in-memory storage and the documented local URI form selects local persistence. Unsupported or malformed schemes fail with a storage/configuration error.

```python
storage = storage_from_uri("memory://")
```

URI support is version-specific; consult the [Consumer Guide](/semantic-context-engine/docs/consumer-guide-index/) for exact forms and path rules.
