---
title: RuntimeView.detail
description: Retrieve details for one to three catalog objects.
---

# RuntimeView.detail

**Signature:** `detail(self, objects, columns=None)`

`objects` must be a list or tuple of 1–3 distinct string object keys. `columns`, when provided, must be a list or tuple of column-name strings; it limits the columns included for each requested object.

On success, the method returns a mapping with `disponivel: true`, `objetos` (the requested object details), relationship sections, `override_conflicts`, `catalog_version`, and `override_revision`; a stale view can additionally include `estado: "stale"`. Unavailable state and invalid arguments return `{"disponivel": false, "motivo": ...}`. In 0.3.0a1 these validation failures are returned as data rather than raised as exceptions. The method is storage-backed and does not access the source or a model.

```python
result = view.detail(["sales"], columns=["revenue"])
assert result["disponivel"] is True
assert result["objetos"][0]["chave"] == "sales"
```

For the `view` setup, use the tested offline [quickstart](/semantic-context-engine/docs/getting-started/#quickstart--offline-example), then `view = load_view(storage, config.namespace)`. The website example check now runs this call against that synthetic published fixture.

Invalid cases include no keys, more than three keys, duplicate keys, non-string keys, unknown objects, invalid `columns`, and keys outside configured scope. Check `disponivel` and `motivo` before consuming details. Use [`as_tool()`](/semantic-context-engine/docs/reference/runtime-view-as-tool/) for the standardized `status` envelope.
