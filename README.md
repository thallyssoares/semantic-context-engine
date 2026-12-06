# Semantic Context Engine

![SCE: structural, semantic, and relationship layers](assets/sce-mark.svg)

**Compile data into reusable semantic context.**

[![PyPI](https://img.shields.io/pypi/v/semantic-context-engine?include_prereleases)](https://pypi.org/project/semantic-context-engine/0.3.0a1/) [![Python](https://img.shields.io/badge/Python-3.10%2B-083CC9)](https://pypi.org/project/semantic-context-engine/) [![License](https://img.shields.io/badge/license-Apache--2.0-083CC9)](LICENSE)

Semantic Context Engine (SCE) is a Python library that compiles database metadata, optional model-generated semantic proposals, and measured relationship evidence into reusable, versioned catalogs.

Compile once. Inspect the evidence. Reuse at runtime.

> Experimental alpha — the API and catalog format may change. SCE records evidence and uncertainty; it does not guarantee correct SQL or establish business definitions.

## Installation

```bash
python -m pip install 'semantic-context-engine[duckdb]==0.3.0a1'
```

Python 3.10+ is required. DuckDB is the reference source adapter. For the optional LangChain integration, install the `langchain` extra.

## Quickstart

Create a catalog from synthetic DuckDB data, publish it to in-process storage, then consume it without a database connection or model client.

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
```

Expected: `published fresh`. This example intentionally uses deterministic compilation only. For semantic enrichment, supply a caller-configured `StructuredLLM` and enable enrichment explicitly. In-process memory storage lasts only for the current process.

## How it works

```text
Allowlisted database objects
        |
        v
Structural metadata
        |
        v
Semantic proposals (optional model)
        |
        v
Relationship evidence (optional aggregate checks)
        |
        v
Versioned catalog  --->  Read-only consumer runtime
```

- **Structural compilation:** inspect schema metadata and track changes.
- **Semantic enrichment:** propose descriptions, roles, grain and formulas; record validation evidence and uncertainty.
- **Relationship analysis:** measure directional matching and join fanout; distinguish proposals from validated evidence.
- **Publication:** apply human overrides, reuse unchanged evidence and publish versioned catalogs.
- **Consumption:** inspect a published catalog from storage, without connecting to the source or model.

## Why relationship evidence matters

In the repository's synthetic retail example, a naive sales-to-target join repeats target records: the sum of targets after the join is 700, while the independently computed reference sum is 400. Valid SQL is not necessarily a valid business answer.

SCE exposes measured join behavior and uncertainty. It does not certify measure additivity, business formulas, or a generic pre-aggregation strategy.

See [the offline demo](examples/demo/run_vertical.py) for the fixture and assertions.

## Integrations

| Component | Available in this alpha |
| --- | --- |
| Source | DuckDB reference adapter |
| Models | Caller-provided StructuredLLM; optional LangChain bridge |
| Storage | MemoryStorage and POSIX LocalStorage |
| Runtime | Read-only catalog loading and bounded callable tool |

Metadata-only compilation is the default. Sampling is opt-in and bounded; review allowlists, transforms and provider retention. The tool scope is not an access control mechanism.

## Documentation and development

- [Detailed consumer guide](docs/consumer-guide.md)
- [Examples](examples/)
- [Changelog](CHANGELOG.md)
- [Source and extension contracts](src/semantic_context_engine/)
- [Issues and feedback](https://github.com/thallyssoares/semantic-context-engine/issues)

## License

Apache-2.0. See [LICENSE](LICENSE).
