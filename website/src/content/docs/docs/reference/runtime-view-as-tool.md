---
title: RuntimeView.as_tool
description: Create a callable adapter for index or selected-detail retrieval.
---

# RuntimeView.as_tool

**Signature:** `as_tool(self, objects=None, columns=None)`

Call `view.as_tool()` with no arguments to create a callable. Invoke the returned callable with no arguments for the catalog index, or with `objects` and optional `columns` for selected detail retrieval. Do not pass object/column arguments to `as_tool()` itself: the 0.3.0a1 implementation raises `TypeError` for that obsolete form.

```python
tool = view.as_tool()
index_result = tool()
detail_result = tool(["sales"], ["revenue"])
```

The argument example names a synthetic fixture only; a real request must use keys present in the published catalog. The returned data preserves the wheel’s field names and status envelope.
