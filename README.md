# Semantic Context Engine

Semantic Context Engine (SCE) compiles an allowlisted warehouse into a versioned semantic catalog. Applications can publish snapshots and load them later through a read-only runtime, without a warehouse connection or model client.

This repository is an internal alpha checkout. The distribution name is configured as `semantic-context-engine`, but the package has not been published. Do not assume `pip install semantic-context-engine` is available from an index. The API and snapshot format may change before a stable release; see [CHANGELOG.md](CHANGELOG.md).

## Install from this checkout

```bash
python -m pip install '.[dev,duckdb]'
python examples/demo/run_vertical.py
```

The synthetic vertical creates a DuckDB database in memory, compiles and validates metadata, applies human overrides, publishes a snapshot, and reads it through the consumer API. Its fake `StructuredLLM` is deterministic test/demo code, not a production model adapter.

## Use DuckDB from an application

```python
import duckdb
from semantic_context_engine import SemanticEngine, LocalStorage
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.duckdb import DuckDBSource

objects = [{"key": "sales", "fqn": "main.sales"}]
connection = duckdb.connect("analytics.duckdb", read_only=True)
config = SemanticConfig({
    "namespace": "analytics",
    "source": {"type": "duckdb"},
    "objects": objects,
    "storage": {"uri": "./semantic-catalog"},
})
engine = SemanticEngine(
    config,
    source=DuckDBSource(connection, objects),
)
preview = engine.sync()                 # dry run
published = engine.sync(publish=True)   # publisher process
view = engine.load_view(scope=["sales", "stores"])  # UI/tool scope hint, not an ACL
catalog_tool = view.as_tool()           # one callable agent tool
index = catalog_tool()                  # {status, catalog_version, override_revision, data}
detail = catalog_tool(["sales"], columns=["revenue"])
connection.close()                       # connection lifecycle belongs to caller
```

Only configured DuckDB objects can be described. The adapter reads metadata and issues bounded aggregate queries for grain and relationship checks; it does not return raw rows. Missing DDL is reported as best-effort metadata. A relation proposal is not approval: aggregate validation determines its status, and forbidden overrides skip validation.

## Extension contracts

- `Source` describes allowlisted objects and declares its SQL dialect and optional aggregate capabilities. DuckDB is the reference adapter.
- `StorageProtocol` uses namespace-relative keys and requires exclusive artifact creation, compare-and-swap, and locking. `LocalStorage` and in-process `MemoryStorage` implement it. `file://` and local paths select filesystem storage; `memory://` selects ephemeral storage. Other schemes fail explicitly until a backend is implemented.
- A consumer may inject a provider-neutral `StructuredLLM`; no model SDK is required by the core. The adapter receives a typed JSON schema and a 30-second transport timeout, which it must enforce itself. The core retries each stage at most once (two attempts total); it does not claim to cancel a blocking synchronous request.

The runtime reads only published catalogs and overrides. The local filesystem backend uses POSIX `fcntl` locks; supported environments are POSIX systems that provide `fcntl` (the CI validates Ubuntu). Windows support is not claimed. Cloud storage and warehouse adapters are not included.

### Alpha runtime API change

In this internal alpha, `RuntimeView.as_tool()` now returns the single callable
catalog tool. Call it with no arguments for the index or with 1–3 object keys
and optional selected columns for details. The callable always returns a
`status` (`fresh`, `stale`, or `unavailable`), catalog version, override
revision, and `data`. Direct `index()` and `detail()` methods remain available.
This replaces the earlier behavior where calling `as_tool()` immediately
returned an index and passing arguments to `as_tool` performed a detail lookup.
The runtime checks active snapshot and override revisions on every call, even
while cached, and reloads a coherent bundle when either revision changes.
The optional `scope` filters keys and rejects out-of-scope requests; it is a
retrieval boundary for this view, not an authorization control. The tool wrapper
defaults to a 64 KiB serialized payload ceiling and returns
`payload_budget_exceeded` rather than silently truncating results. Formula
expressions served to consumers are limited to validated additive `SUM(x)` or
`SUM(x) / SUM(y)` ratio-of-sums forms over numeric additive base columns; such
validation is schema-level only and does not claim data coverage verification.

## Development checks

```bash
python -m pytest -q
python -m build
```

GitHub Actions is configured for Ubuntu and Python 3.10–3.13. The matrix has not been verified for this working branch until Actions runs on its commit. CI discovers the full pytest suite, checks Ruff lint and formatting, and runs mypy with untyped function bodies checked across the complete `src/semantic_context_engine` package. It builds wheel and sdist, checks metadata with Twine, and installs core-only wheel, wheel with DuckDB, and sdist with DuckDB into separate virtual environments. The wheel and sdist consumers run the vertical demo outside the checkout without editable installs or `PYTHONPATH`; the core-only install checks the CLI and packaged instruction resource. The `semantic` CLI remains available for local inspection and publication.


### Engine import migration

`SemanticEngine` is implemented in `semantic_context_engine.engine` and exported
from the package root. The previous `semantic_context_engine.config.SemanticEngine`
import remains as a compatibility alias for this release; `SemanticConfig` and
`load_config` remain in `semantic_context_engine.config`. The removed top-level
`semantic_layer` package is not restored.


### Structural snapshot schema

New structural snapshots are written with `schema_version: 1`, independent of the
package version. Reads of the unversioned alpha shape are validated and migrated
in memory with documented defaults; the original immutable artifact is not
rewritten. Unknown fields, malformed artifacts, and unsupported schema versions
fail closed. Export and rebuild from the source to move an unsupported artifact
forward.

### Error boundaries

Public sync reports, CLI output, relationship cautions, and runtime availability
messages use stable generic labels for adapter and backend failures. Original
exceptions remain available as chained causes for internal debugging; callers
should handle `SourceError`, `StorageError`, `ProviderError`,
`UnsupportedCapabilityError`, and the validation/conflict subclasses. Reports
preserve detailed messages for locally generated metadata validation errors for
compatibility. Configuration, override, snapshot, semantic artifact, report,
source capability, provider stage output, and relationship metric boundaries
have explicit contracts. Provider stage outputs and persisted JSON artifacts use
Pydantic; some in-memory orchestration records remain typed dataclasses or
runtime-checked mappings. These internal representations are not separate stable
consumer APIs.
