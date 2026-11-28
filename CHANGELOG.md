# Changelog

## 0.2.0 (internal alpha; not published)

- Added read-only runtime views over published semantic catalog snapshots.
- Added callable agent-tool access with explicit fresh, stale, and unavailable states, scope filtering, and a serialized payload budget.
- Added coherent snapshot and human-override refresh checks, SQL AST lineage and guarded aggregate query generation, typed provider-neutral structured output, and stable sanitized error categories.
- Added a synthetic DuckDB vertical demo, full test discovery, packaging checks, and isolated wheel/source-distribution consumer checks in CI.
- The alpha API includes breaking migrations: `RuntimeView.as_tool()` is a callable factory; `SemanticEngine` is implemented in `semantic_context_engine.engine`; and the former top-level `semantic_layer` package is removed. Snapshot schema v1 is independent of package version; older unversioned snapshots are validated and migrated in memory, while unknown versions fail closed.
- POSIX `fcntl` is required by the local filesystem backend. Windows support, production model adapters, cloud storage, and warehouse adapters are not claimed. No public package release is implied by this changelog.
