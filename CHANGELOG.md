# Changelog

## 0.3.0 (internal candidate; not published)

- No-op publication now checks the pinned active-pointer token and human-override revision under the shared publication lock for the structural-diff `no_changes` path as well as same-version publication. A stale compiler returns a conflict without writing a candidate snapshot; same-version semantic changes fail explicitly to preserve immutable artifacts.
- Relationship aggregates remain reusable when only semantic roles, formulas, or grain evidence change. Per-measure guidance is regenerated from the current semantic basis and object overrides; runtime suppresses guidance whose stored basis no longer matches. Conditional additive advice requires verified grain that includes the join keys.
- The OpenAI live smoke test requires the separate `SCE_RUN_OPENAI_LIVE_SMOKE=1` opt-in in addition to `OPENAI_API_KEY`; normal tests and CI skip the live request. Provider verification remains mocked-only unless that separately authorized smoke succeeds.
- Relation work budgets count aggregate SQL statements for metered multi-statement adapters, pass the remaining budget into that adapter, and leave work retryable if the result cannot be completed within the cap. A failure reports known executed statements; an unmetered failure reserves the remaining pair budget and marks the count unknown.
- Added `SemanticEngine.sync(recompile=True)` for explicit object-level semantic re-enrichment; unchanged syncs retain the no-provider-call behavior.
- Relationship warnings now expose a conditional, metric-agnostic pre-aggregation hint only for a narrow verified exact-key pattern. The hint does not certify ratios, repeated budgets, or other non-additive measures; many-to-many joins do not receive an `aggregate_first` hint.
- Runtime emits ratio-of-sums formulas with `NULLIF(denominator, 0)` so zero/NULL denominators yield NULL rather than a divide-by-zero result.
- Direct snapshot activation and low-level publication now serialize their pointer compare-and-swap with override writes using the storage lock. Slow validation remains outside the critical section and stale activation still fails its compare-and-swap.
- Added packaged, versioned prompt templates for the existing provider-neutral stages; prompt text and a bundle hash are included in semantic provenance. The optional OpenAI transport is described below; the core remains provider-neutral.
- Added opt-in DuckDB JSON path profiling to a bounded configured depth for declared discriminator slices, with parameterized values, bounded key/slice counts and aggregate-only outputs; sampling and other dialects remain unsupported.
- Added bounded deterministic hierarchy checks for configured semantic dimension/id roles, including NULL-aware functional dependencies, empty-data unverified state and transitive reduction of verified edges.
- Persisted opt-in JSON key/type/slice/count evidence in structural artifacts and included the observed variant schema in structural fingerprints.
- Added aggregate-only formula operand coverage by explicitly approved discriminator slice, typed conditional relation filters for approved values, an explicit hierarchy-column restriction and suppression of cyclic/equivalent edges.
- Added deterministic evaluation records/scoring and an E01–E12 synthetic pocket matrix that separates semantic failures from infrastructure errors. V3 remains partial: no live-provider verification or agent-level A/B evaluation.
- Added an optional OpenAI Responses structured-output adapter with strict schemas, one shared client, bounded retry integration, sanitized errors and usage/duration provenance. Requests set `store=false`; provider-side retention beyond that setting depends on provider policy. Mocked transport tests pass; live provider verification is not performed.
- Added unique full-coverage formula candidate selection from semantically proposed operands, per-approved-slice grain evidence, and bounded date/month and approved JSON-path relationship transforms. Ambiguous, unverified, unsupported, and empty-slice evidence remains explicit.
- Verification is local and CI-only. The OpenAI adapter has mocked-transport coverage; no live-provider verification or agent-level A/B evaluation is claimed. This version has not been published.

## 0.2.0 (internal alpha; not published)

- Added read-only runtime views over published semantic catalog snapshots.
- Added callable agent-tool access with explicit fresh, stale, and unavailable states, scope filtering, and a serialized payload budget.
- Added coherent snapshot and human-override refresh checks, SQL AST lineage and guarded aggregate query generation, typed provider-neutral structured output, and stable sanitized error categories.
- Added a synthetic DuckDB vertical demo, full test discovery, packaging checks, and isolated wheel/source-distribution consumer checks in CI.
- The alpha API includes breaking migrations: `RuntimeView.as_tool()` is a callable factory; `SemanticEngine` is implemented in `semantic_context_engine.engine`; and the former top-level `semantic_layer` package is removed. Snapshot schema v1 is independent of package version; older unversioned snapshots are validated and migrated in memory, while unknown versions fail closed.
- POSIX `fcntl` is required by the local filesystem backend. Windows support, production model adapters, cloud storage, and warehouse adapters are not claimed. No public package release is implied by this changelog.
