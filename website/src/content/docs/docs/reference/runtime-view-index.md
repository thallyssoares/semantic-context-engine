---
title: RuntimeView.index
description: Retrieve the compact object index directly from a runtime view.
---

# RuntimeView.index

**Signature:** `index(self)`

`index()` returns a list of catalog entries. Each entry contains `chave` (object key), `tabela` (fully qualified name), and `descricao`. If the view cannot refresh an active snapshot, the 0.3.0a1 method returns `{"disponivel": false, "motivo": ...}` instead of raising for that unavailable state. This direct method does not wrap the result in `status`, `catalog_version`, or `override_revision`; use [`as_tool()`](/semantic-context-engine/docs/reference/runtime-view-as-tool/) when the standardized callable envelope is needed.

```python
entries = view.index()
assert isinstance(entries, list)
# For a published synthetic sales fixture: entries[0]["chave"] == "sales"
```

For the `view` setup, run the tested offline [quickstart](/semantic-context-engine/docs/getting-started/#quickstart--offline-example), then create it with `view = load_view(storage, config.namespace)`. The website example check now asserts this method against the same published synthetic fixture.

When the view is unavailable, inspect the returned `disponivel` and `motivo` fields before consuming entries. Scope filtering applies to the index; `scope` is a relevance/retrieval boundary for this view, not authorization.
