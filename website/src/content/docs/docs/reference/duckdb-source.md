---
title: DuckDBSource
description: Offline DuckDB source adapter and aggregate-query guard.
---

# DuckDBSource

**Import:** `from semantic_context_engine.sources.duckdb import DuckDBSource, assert_aggregate_only_query`

```python
DuckDBSource(connection, objects: Iterable[dict])
assert_aggregate_only_query(query, dialect="duckdb") -> None
```

`DuckDBSource` reads the explicitly configured object list through a caller-provided DuckDB connection. The adapter is available with the optional DuckDB dependency installed. It supports offline synthetic examples and does not create a connection for you.

`assert_aggregate_only_query` rejects query forms outside the aggregate-only guard accepted by the source. It may raise the source/query validation error used by the wheel. Do not treat this static query check as a substitute for database permissions.

```python
import duckdb
from semantic_context_engine.sources.duckdb import DuckDBSource
connection = duckdb.connect(":memory:")
connection.execute("create table sales (region varchar, revenue integer)")
source = DuckDBSource(connection, [{"key": "sales", "fqn": "main.sales"}])
```

This uses only an in-memory synthetic table.
