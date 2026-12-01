# Semantic Context Engine

Semantic Context Engine (SCE) compiles an allowlisted warehouse into a versioned semantic catalog. Applications can publish snapshots and load them later through a read-only runtime, without a warehouse connection or model client.

This repository contains the internal `0.3.0` candidate for `semantic-context-engine`; it has not been published, so do not assume `pip install semantic-context-engine` is available from an index. The API and snapshot format may change before a stable release; see [CHANGELOG.md](CHANGELOG.md). Provider verification is limited to mocked transport tests: no live-provider run or agent-level A/B evaluation is claimed.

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

Relationship fanout warnings are directional and do not establish metric safety. A narrow pre-aggregation hint may be emitted only when both grains are verified, the join is an exact-key many-to-one pattern, and no conditions or transformations are involved. Even then it is conditional: measures must be checked individually, ratios must be recomputed from additive operands, and repeated/non-additive values must not be summed. Many-to-many joins receive no generic pre-aggregation hint. These semantics are still partial V3 work.

Relationship details also include per-measure guidance derived from the proposed semantic role and measured directional join evidence. This guidance distinguishes additive from non-additive measures and names the evidence/reason; it remains conditional, does not certify the proposed role, and does not infer a consumer's target grain. Consumers must confirm the intended grain and business formula before applying it.

Guidance is bound to the entity roles, formulas, and grain evidence used to compute it. Explicit recompilation may reuse measured relationship aggregates, but recalculates the semantic guidance from the refreshed entity. Object-level human role, formula, or grain overrides change that guidance basis; until a sync refreshes the relationship record, runtime omits stale advice and reports its status as `stale`. Legacy relationship advice without a basis signature is omitted as `unverified`. An additive recommendation is conditional only when verified grain covers the join keys, the measured side preserves rows, and key coverage is complete.

When runtime serves a validated ratio-of-sums formula, it wraps the summed denominator in `NULLIF(..., 0)` so empty or zero denominators produce NULL.

DuckDB can optionally profile JSON key paths and types to a configured depth of at most four, for up to 16 explicitly approved discriminator values per object. The result is capped at 256 paths and contains aggregate counts, never JSON leaf values; discovered key/type/slice evidence is stored in structural `variant_keys` and changes the fingerprint. Approved discriminator values become slice identifiers in saved evidence and runtime responses, so approve only values safe to persist and expose; unapproved values are excluded from profile results and are not added to model prompts. JSON key names and types are metadata too and may themselves be sensitive; allowlist only profiles whose keys, types, and approved slice values are safe for the configured storage and consumer/provider policy. Sampling and other source dialects are not supported yet. Formula coverage can use an opt-in `discriminator_profiles` allowlist on the object, returning count/non-null aggregates for proposed operands per approved slice. Among semantically plausible model-proposed candidates, a unique full-coverage candidate can be selected; ties, incomplete evidence, and exhausted budgets remain ambiguous or unverified. Coverage does not establish business meaning or approve a formula. Per-discriminator grain checks have a separate `discriminator_query_budget_per_object` (default `0`). Hierarchy inference is opt-in through `enrichment.hierarchy_query_budget_per_object` (default `0`) and checks only columns classified as dimensions or IDs using NULL-aware aggregate functional dependencies. You can further restrict candidates with `hierarchy_columns`. Empty data remains unverified; cycles/equivalent labels are suppressed from the exposed graph.

DuckDB validates declared conditional candidates with a bounded typed filter DSL (`eq`, `in`, `is_null`, `not_null`). Equality and membership filters must use explicitly approved discriminator values; reports state that metrics cover filtered rows. Supported relationship key transforms are identity, date, month, and approved JSON scalar paths with type checks; arbitrary expressions and time-only joins remain unsupported. JSON-path mappings require an approved discriminator condition. Formula coverage is aggregate evidence and does not replace human definition review. The deterministic evaluation helpers include a synthetic E01–E12 pocket matrix and separate infrastructure or blocked cases from quality scores; this is not the full agent-level A/B harness or live-model evaluation.

## Extension contracts

- `Source` describes allowlisted objects and declares its SQL dialect and optional aggregate capabilities. DuckDB is the reference adapter. Legacy `relationship_metrics` calls represent one aggregate SQL statement. Adapters requiring multiple statements implement `relationship_metrics_counted`; it receives the remaining budget, must enforce it before execution, and returns the exact statement count. This is a cooperative adapter contract: the core checks reported counts and withholds further work when the budget is exhausted, but cannot prevent an external adapter from issuing extra statements internally or independently prove that its reported count is truthful. If execution fails after SQL starts, the adapter reports the count with `AggregateQueryExecutionError`; an unmetered failure reserves the rest of the pair budget and marks the report count unknown.
- `StorageProtocol` uses namespace-relative keys and requires exclusive artifact creation, compare-and-swap, and locking. `LocalStorage` and in-process `MemoryStorage` implement it. `file://` and local paths select filesystem storage; `memory://` selects ephemeral storage. Other schemes fail explicitly until a backend is implemented.
- A consumer may inject a provider-neutral `StructuredLLM`; no model SDK is required by the core. The adapter receives a typed JSON schema and a 30-second transport timeout, which it must enforce itself. The core retries each stage at most once (two attempts total); it does not claim to cancel a blocking synchronous request.
- Ordinary unchanged syncs reuse prior enrichment without provider calls. Source-data changes that do not alter metadata fingerprints are therefore not detected automatically. Set `recompile=True` explicitly on `SemanticEngine.sync()` to refresh object-level semantic enrichment, including grain and hierarchy evidence; set `recompute_relations=True` separately when relationship evidence also needs forced revalidation. Runtime exposes only hierarchy paths supported by verified, non-vacuous edge evidence, alongside the evidence/status details; failed or unverified chains are not served as verified paths.
- Packaged stage prompts are versioned and passed to the adapter with structural metadata as untrusted evidence. The optional `semantic-context-engine[openai]` extra provides a Responses API adapter that requests strict JSON-schema output, sends no tools, sets `store=false`, applies the stage timeout, and disables SDK retries so core retry limits remain authoritative. `store=false` disables response storage for later API retrieval; it does not promise zero provider-side retention under every policy or exception. The adapter is covered by mocked-transport tests only; no live-provider smoke test has been run. Provider policy and configuration determine how metadata is transmitted; do not send secrets, raw rows, or sensitive metadata without an approved provider configuration.
- The live OpenAI smoke test is skipped unless both `OPENAI_API_KEY` and the separate `SCE_RUN_OPENAI_LIVE_SMOKE=1` opt-in are present. It sends a small synthetic taxonomy request and may incur provider charges. Ordinary tests and CI do not make a live request; real provider compatibility remains unverified until an authorized smoke run succeeds.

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

GitHub Actions is configured for Ubuntu and Python 3.10–3.13. The matrix has not been verified for this working branch until Actions runs on its commit. CI discovers the full pytest suite, checks Ruff lint and formatting, and runs mypy with untyped function bodies checked across the complete `src/semantic_context_engine` package. It builds wheel and sdist, checks metadata with Twine, and installs core-only wheel, wheel with DuckDB, sdist with DuckDB, and wheel with the optional OpenAI extra into separate virtual environments. The wheel and sdist consumers run the vertical demo outside the checkout with isolated Python and no editable install or `PYTHONPATH`; core-only checks the CLI, runtime unavailable behavior and packaged instruction resource, and the OpenAI-extra consumer checks SDK/client initialization without making a request. The `semantic` CLI remains available for local inspection and publication.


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
