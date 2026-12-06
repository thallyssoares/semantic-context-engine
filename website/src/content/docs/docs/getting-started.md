---
title: Getting started
---

## Installation

The Semantic Context Engine 0.3.0a1 is available as a pre-release package on PyPI. To install with DuckDB support:

```bash
python -m pip install 'semantic-context-engine[duckdb]==0.3.0a1'
```

Python 3.10+ is required. DuckDB is the reference source adapter.

## Quickstart — offline example

The following example uses synthetic in-memory data. No provider account or network connection is required.

```python
import duckdb
from semantic_context_engine import MemoryStorage, SemanticEngine, load_view
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.duckdb import DuckDBSource

connection = duckdb.connect(":memory:")
connection.execute("CREATE TABLE sales (order_id INTEGER, revenue DOUBLE)")
connection.execute("INSERT INTO sales VALUES (1, 25.0), (2, 40.0)")

objects = [{"key": "sales", "fqn": "main.sales"}]
config = SemanticConfig({
    "namespace": "quickstart",
    "source": {"type": "duckdb"},
    "objects": objects,
    "storage": {"uri": "memory://"},
})
storage = MemoryStorage()
engine = SemanticEngine(
    config,
    registry=Registry(storage, config.namespace),
    source=DuckDBSource(connection, objects),
)

report = engine.sync(publish=True)
connection.close()

catalog = load_view(storage, config.namespace).as_tool()
print(report["status"], catalog()["status"])
# Output: published fresh
```

This example uses synthetic DuckDB in-memory data. The `MemoryStorage` lasts only for the current process. No provider or model is called.

## Publication & Load cycle

1. **Publish:** `engine.sync(publish=True)` compiles the catalog and saves it to the specified storage.
2. **Load:** `load_view(storage, namespace)` creates a `RuntimeView` that can be converted into a callable tool via `.as_tool()`.
3. **Consumption:** The callable can be invoked without the data source or model: `catalog_tool()` returns `{status, catalog_version, override_revision, data}`.

`as_tool()` returns a callable. Invoke that callable with no arguments for the index, or with 1–3 object keys and optional selected columns for details.

## MemoryStorage vs persistent local storage

**MemoryStorage** is ephemeral: data is lost when the process ends. It is suitable for quickstarts and testing.

**Persistent local storage** uses a local filesystem path. The following example requires an existing read-only DuckDB file `analytics.duckdb` with a `main.sales` table. Replace the path and object list to match your data; this is a separate example and must start in a fresh process or connection.

```python
import duckdb
from semantic_context_engine import SemanticEngine
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.sources.duckdb import DuckDBSource

connection = duckdb.connect("analytics.duckdb", read_only=True)
objects = [{"key": "sales", "fqn": "main.sales"}]
config = SemanticConfig({
    "namespace": "persistent",
    "source": {"type": "duckdb"},
    "objects": objects,
    "storage": {"uri": "./semantic-catalog"},
})
engine = SemanticEngine(
    config,
    source=DuckDBSource(connection, objects),
)
published = engine.sync(publish=True)  # saves to ./semantic-catalog/
connection.close()

# The catalog persists on the filesystem; reinitializations do not delete it.
view = engine.load_view(scope=["sales"])
catalog_tool = view.as_tool()
# The callable can be invoked without the original connection.
result = catalog_tool()
# result contains status, catalog_version, override_revision and data
```

Note: The publish/load cycle can be repeated. Each `sync` with `publish=True` can apply human overrides and regenerate the versioned catalog.
