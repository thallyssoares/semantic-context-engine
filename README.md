# Semantic Context Engine

Semantic Context Engine (SCE) compiles an allowlisted warehouse into a versioned semantic catalog. Applications can publish snapshots and load them later through a read-only runtime, without a warehouse connection or model client.

This repository contains the experimental `0.3.0a1` alpha candidate for `semantic-context-engine`; it has not been published, so do not assume `pip install semantic-context-engine` is available from an index. The API and snapshot format may change before a stable release; see [CHANGELOG.md](CHANGELOG.md). Provider verification is limited to mocked transport tests: no live-provider run or agent-level A/B evaluation is claimed.

## Quickstart from a built wheel

Build from this checkout and install the wheel with the DuckDB extra into a virtual environment:

```bash
python -m pip install build
python -m build --wheel
python -m pip install "dist/semantic_context_engine-0.3.0a1-py3-none-any.whl[duckdb]"
```

Run the following offline example. It uses synthetic in-memory data and a deterministic fake model; `MemoryStorage` lasts for the life of this process. No provider account is required.

```python
import duckdb
from semantic_context_engine import DeterministicFakeLLM, MemoryStorage, SemanticEngine, load_view
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.duckdb import DuckDBSource

connection = duckdb.connect(':memory:')
connection.execute('CREATE TABLE sales (order_id INTEGER, revenue DOUBLE)')
connection.execute('INSERT INTO sales VALUES (1, 25.0), (2, 40.0)')
objects = [{'key': 'sales', 'fqn': 'main.sales'}]
config = SemanticConfig({'namespace': 'quickstart', 'source': {'type': 'duckdb'}, 'objects': objects, 'storage': {'uri': 'memory://'}})
storage = MemoryStorage()
engine = SemanticEngine(config, registry=Registry(storage, config.namespace), source=DuckDBSource(connection, objects), llm=DeterministicFakeLLM())
report = engine.sync(publish=True, enrich=True, relations=False)
assert report['status'] == 'published', report
connection.close()
result = load_view(storage, config.namespace).as_tool()()
assert result['status'] == 'fresh', result
print('published:', report['status'], '| runtime:', result['status'])
```

The output is `published: published | runtime: fresh`. For a larger example from a source checkout, run `python examples/demo/run_vertical.py` after installing the DuckDB extra.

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
view = engine.load_view(scope=["sales"])  # UI/tool scope hint, not an ACL
catalog_tool = view.as_tool()           # one callable agent tool
index = catalog_tool()                  # {status, catalog_version, override_revision, data}
detail = catalog_tool(["sales"], columns=["revenue"])
connection.close()                       # connection lifecycle belongs to caller
```

Only configured DuckDB objects can be described. The adapter reads metadata and issues bounded aggregate queries for grain and relationship checks; it does not return raw rows. Missing DDL is reported as best-effort metadata. A relation proposal is not approval: aggregate validation determines its status, and forbidden overrides skip validation.

Relationship fanout warnings and aggregate metrics are directional: they describe join behavior, not measure additivity or safe aggregation. SCE does not currently establish a consumer target grain or measure-specific pre-aggregation safety, so it emits no generic pre-aggregation recommendation. In particular, consumers must not infer an operation from fanout, a proposed column role, or a legacy non-null `aggregate_first`/`recommended_preaggregation`; runtime withdraws such legacy advice. `aggregation_safety.status` and `recommended_preaggregation` state whether safety was established. `measure_guidance` is a conditional, evidence-limited aid based on proposed roles and measured direction; it does not verify business meaning, formula, or the consumer's intended grain. Check each measure and recompute ratios only from approved additive operands.

Relationship details also include per-measure guidance derived from the proposed semantic role and measured directional join evidence. The proposal's provenance is identified as needing review; the guidance distinguishes additive from non-additive treatment and names its evidence/reason. It remains conditional, does not certify the proposed role or business formula, and does not infer a consumer's target grain. Consumers must confirm intended grain and formula before applying it. Runtime labels model-authored relationship prose with `anotacoes_llm_status: unverified` (or `not_provided`); this covers `serve_para` annotations, while `cuidado` can combine deterministic warnings with unverified model text. Legacy records containing `cuidado` without annotation provenance are labeled `indeterminate`: older versions may have concatenated model prose with deterministic warnings, so runtime preserves the alert but cannot establish its origin. Human override reasons remain identified as human-authored. These fields explain the record but never supersede structured verdict, `served`, directional metrics, human overrides, or `aggregation_safety`; if prose conflicts with structured fields, the structured fields control.

Guidance is bound to the entity roles, formulas, and grain evidence used to compute it. Explicit recompilation may reuse measured relationship aggregates, but recalculates semantic guidance from the refreshed entity. Object-level human role, formula, or grain overrides change that guidance basis; until a sync refreshes the relationship record, runtime omits stale advice and reports its status as `stale`. Runtime also withdraws legacy pre-aggregation advice even when an old signature matches, because that signature alone does not establish measure safety; such advice is reported as `not_established` or `stale` when its basis differs. Per-measure additive guidance is conditional only when verified grain covers the join keys, the measured side preserves rows, and key coverage is complete; it still does not specify a consumer's target grain or a safe pre-aggregation operation.

When runtime serves a validated ratio-of-sums formula, it wraps the summed denominator in `NULLIF(..., 0)` so empty or zero denominators produce NULL.

DuckDB can optionally profile JSON key paths and types to a configured depth of at most four, for up to 16 explicitly approved discriminator values per object. The result is capped at 256 paths and contains aggregate counts, never JSON leaf values; discovered key/type/slice evidence is stored in structural `variant_keys` and changes the fingerprint. Approved discriminator values become slice identifiers in saved evidence and runtime responses, so approve only values safe to persist and expose; unapproved values are excluded from profile results and are not added to model prompts. JSON key names and types are metadata too and may themselves be sensitive; allowlist only profiles whose keys, types, and approved slice values are safe for the configured storage and consumer/provider policy. JSON profiling through other source dialects is not supported yet. Formula coverage can use an opt-in `discriminator_profiles` allowlist on the object, returning count/non-null aggregates for proposed operands per approved slice. Among semantically plausible model-proposed candidates, a unique full-coverage candidate can be selected; ties, incomplete evidence, and exhausted budgets remain ambiguous or unverified. Coverage does not establish business meaning or approve a formula. Per-discriminator grain checks have a separate `discriminator_query_budget_per_object` (default `0`). Hierarchy inference is opt-in through `enrichment.hierarchy_query_budget_per_object` (default `0`) and checks only columns classified as dimensions or IDs using NULL-aware aggregate functional dependencies. You can further restrict candidates with `hierarchy_columns`. Empty data remains unverified; cycles/equivalent labels are suppressed from the exposed graph.

DuckDB validates declared conditional candidates with a bounded typed filter DSL (`eq`, `in`, `is_null`, `not_null`). Equality and membership filters must use explicitly approved discriminator values; reports state that metrics cover filtered rows. Supported relationship key transforms are identity, date, month, and approved JSON scalar paths with type checks; arbitrary expressions and time-only joins remain unsupported. JSON-path mappings require an approved discriminator condition. Formula coverage is aggregate evidence and does not replace human definition review. The deterministic evaluation helpers include a synthetic E01–E12 pocket matrix and separate infrastructure or blocked cases from quality scores; this is not the full agent-level A/B harness or live-model evaluation.

Optional profiling and sampling are separate controls. Profiling returns bounded aggregate statistics; sampling returns actual values only when `enrichment.sampling.enabled` is true and the object has an explicit per-column `allowed_columns` entry. Supported sample modes are `rows` and `distinct`. The configuration bounds rows, values per column, bytes per value/payload and query count. DuckDB's reference adapter currently enforces query and size limits; it does not expose a portable query execution timeout. Other adapters must truthfully implement the bounded source contract; the core cannot prevent a nonconforming external adapter from doing extra work internally. An optional `sample_transform(object_key, column, value)` is applied before any value enters model context. Transform output that is not a JSON scalar or exceeds limits is rejected; SCE does not truncate oversized values. SCE does not intentionally put sample values into persisted semantic artifacts or reports. Its persistence check rejects direct textual echoes (exact values and simple substring/token matches), but this is not a general data-loss-prevention guarantee: paraphrases, encoded values, aggregates, calculations, or other derived information may not match the textual check. Keep allowlists narrow, transform or redact sensitive values before context, and apply your provider's retention and tracing controls. SCE itself does not trace sample payloads.

The relational proposal stage receives a byte-bounded projection of the current enriched artifact: entity purpose/descriptions, column descriptions/roles, families, proposed versus verified grain, time columns, formulas, verified hierarchies, discriminator evidence, limitations and relevant effective human overrides. It does not receive arbitrary raw samples. If required evidence cannot fit the configured internal projection bound, the stage fails explicitly rather than silently dropping it. Deterministic validation remains authoritative for relationship acceptance and measured metrics.

## Extension contracts

- `Source` describes allowlisted objects and declares its SQL dialect and optional aggregate capabilities. DuckDB is the reference adapter. Legacy `relationship_metrics` calls represent one aggregate SQL statement. Adapters requiring multiple statements implement `relationship_metrics_counted`; it receives the remaining budget, must enforce it before execution, and returns the exact statement count. This is a cooperative adapter contract: the core checks reported counts and withholds further work when the budget is exhausted, but cannot prevent an external adapter from issuing extra statements internally or independently prove that its reported count is truthful. If execution fails after SQL starts, the adapter reports the count with `AggregateQueryExecutionError`; an unmetered failure reserves the rest of the pair budget and marks the report count unknown.
- `StorageProtocol` uses namespace-relative keys and requires exclusive artifact creation, compare-and-swap, and locking. `LocalStorage` and in-process `MemoryStorage` implement it. `file://` and local paths select filesystem storage; `memory://` selects ephemeral storage. Other schemes fail explicitly until a backend is implemented.
- A consumer may inject a provider-neutral `StructuredLLM`; no model SDK is required by the core. The optional `semantic-context-engine[langchain]` extra adds `LangChainStructuredLLM`, which accepts an already instantiated `langchain_core` `BaseChatModel`, calls `with_structured_output()` with SCE's Pydantic stage schema and validates the parsed response again locally. The consumer chooses and configures the provider/model, credentials, transport, timeout and retry behavior. SCE does not mutate the supplied model, execute returned tools, promise a universal network timeout, or claim to cancel a blocking synchronous request. The core retries a transient stage failure at most once (two attempts total); configure the supplied model's own retries (for example `max_retries=0` where supported) to avoid nested retries. Unsupported structured output and incomplete/invalid responses fail closed without a text-generation fallback.
- Enrichment failures keep the backward-compatible `enrichment_failed` labels and add bounded `enrichment_diagnostics` records with object, stage, category, code, retryability, safe structural-column references/counts, and available adapter telemetry. Provider exception messages, prompts, arbitrary model values and rows are not copied to reports. Missing token/identity values remain unknown; adapter invocation counts are not necessarily HTTP request counts because an injected model may perform internal retries or multiple requests. `SemanticEngine.sync(..., fail_fast=True)` stops after the first object/stage failure, records completed/failed/skipped/unattempted stages, bypasses relations and publication, and preserves the active artifact. The default remains `fail_fast=False`, which can collect more failures but still never publishes partial semantic output.
- The family-classification Pydantic schema enumerates the supported column roles (`dimension`, `id`, `date`, `additive_measure`, `non_additive_measure`, `flag`, `text`, `technical`); arbitrary role strings fail schema validation before semantic compilation.
- The core intentionally accepts the `StructuredLLM` contract, not arbitrary provider objects as `SemanticEngine(llm=...)`; this avoids importing LangChain or guessing which provider API an object implements. Wrap an instantiated LangChain model explicitly with `LangChainStructuredLLM(model)`. A consumer-specific adapter can implement the same small contract:

  ```python
  class ConsumerStructuredLLM:
      model_name = "consumer-configured-model"
      prompt_version = "consumer-prompt-v1"

      def __init__(self, generate_structured):
          self.generate_structured = generate_structured

      def generate(self, stage, context, schema, *, timeout_seconds):
          # Call your client's structured-output API here and enforce its timeout.
          # Return a mapping that conforms to the supplied JSON schema.
          return self.generate_structured(
              stage=stage,
              context=context,
              schema=schema,
              timeout_seconds=timeout_seconds,
          )
  ```

  Configure that adapter with the consumer's client before injection; the client method shown is the consumer integration point, not an SCE API.
- Ordinary unchanged syncs reuse prior enrichment without provider calls. Source-data changes that do not alter metadata fingerprints are therefore not detected automatically. Set `recompile=True` explicitly on `SemanticEngine.sync()` to refresh object-level semantic enrichment, including grain and hierarchy evidence; set `recompute_relations=True` separately when relationship evidence also needs forced revalidation. Runtime exposes only hierarchy paths supported by verified, non-vacuous edge evidence, alongside the evidence/status details; failed or unverified chains are not served as verified paths.
- Semantic entities record provider/model, stage prompt and bundle hash, structural input revision, profiling/sampling policy revisions, and known call/usage/latency deltas. Relationship proposal provenance is recorded separately from measured join metrics; it records its semantic input revision and available model/usage metadata. If relationship evidence is reused, the prior proposal provenance is retained and measured metrics are not queried again solely because semantic guidance changed.
- Packaged stage prompts are versioned and passed with structural and eligible semantic evidence as untrusted input. Provider policy and consumer configuration determine how metadata is transmitted; do not send secrets or sensitive metadata without an approved provider configuration. SCE does not configure provider-side retention or external tracing.
- The provider-independent full compile smoke is skipped unless `SCE_RUN_LIVE_SMOKE=1` and a consumer-supplied `SCE_LANGCHAIN_MODEL_FACTORY=module:callable` are set. The optional approved-sampling leg has its own `SCE_RUN_LIVE_SMOKE_SAMPLING=1` opt-in and explicit synthetic-column allowlist. These tests can make provider requests and incur charges; ordinary tests and CI do not make live requests. A successful request verifies integration and schema flow only, not semantic correctness. No live provider request has been run for this candidate.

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
Enrichment also reports `temporal_conflicts` when structural date/time types,
the proposed column roles, and the selected `time_column` disagree. These are
review signals, not automatic role rewrites; runtime continues to honor valid
human overrides and marks the affected conflict. Older semantic artifacts get
the same type/role check at read time.

Generated formula candidates are exposed separately as `formula_proposals`.
Each preserves operand order and distinguishes the proposed operator, schema
checks, slice coverage, numerical evidence, and human approval. A two-operand
legacy proposal has operator `unknown`; it is never promoted to
`ratio_of_sums` by operand count. Formula proposals are not executable SQL and
are not approval. Runtime formula expressions still come only from the
restricted, schema-validated human override contract.

## Development checks

```bash
python -m pytest -q
python -m build
```

GitHub Actions is configured for Ubuntu and Python 3.10–3.13. CI exercises minimum runtime dependencies without LangChain, then installs the development/optional integration dependencies for the full suite. It checks Ruff lint and formatting, mypy with untyped function bodies checked across `src/semantic_context_engine`, builds wheel and sdist, checks metadata with Twine, and installs core-only wheel, wheel with DuckDB, sdist with DuckDB, and wheel with the optional LangChain extra into separate virtual environments. The wheel and sdist consumers run the vertical demo outside the checkout with isolated Python and no editable install or `PYTHONPATH`; core-only checks the CLI, runtime unavailable behavior and packaged instruction resource, and the LangChain-extra consumer checks bridge imports without a provider request. The `semantic` CLI remains available for local inspection and publication.

Executable shared-model example (the consumer installs its chosen provider package and configures credentials/transport):

```python
from langchain_openrouter import ChatOpenRouter
from semantic_context_engine import SemanticEngine
from semantic_context_engine.integrations.langchain import LangChainStructuredLLM

model = ChatOpenRouter(model="provider/model", temperature=0, max_retries=0)
engine = SemanticEngine(config=config, source=source, llm=LangChainStructuredLLM(model))
```

Use `enrichment_llm=` and `relations_llm=` to select models per stage; `llm=` remains their shared default. Pass `relations_llm=False` for deterministic-only relationship compilation. No provider is selected implicitly.

### Bring your own model demo

`examples/demo/run_live_demo.py` accepts an already-instantiated `llm`, or separate `enrichment_llm` and `relations_llm` objects. It uses the same canonical synthetic dataset and the real SCE sync, relation, storage, and runtime paths. The helper accepts either an SCE `StructuredLLM` or an instantiated LangChain `BaseChatModel` (which it explicitly wraps); this convenience is local to the example and does not change `SemanticEngine`'s core contract. Sampling defaults to disabled. Set `sampling_enabled=True` only when you intentionally want the approved synthetic sample columns included in model context.

```python
from langchain_openai import ChatOpenAI
from examples.demo.run_live_demo import run_live_demo

model = ChatOpenAI(model="your-chosen-model", temperature=0, max_retries=0)
result = run_live_demo(llm=model, sampling_enabled=False)
print(result)
```

The provider/model, credentials, and transport settings belong to the caller. Calling the helper with a live model makes provider requests; importing it does not. Running the script directly uses a deterministic synthetic fake and makes no live requests. The returned summary includes publication/runtime status, relationship outcomes, target-join comparison, sampling query/byte counts, and known per-stage calls, tokens, latency, and retries; unavailable provider metadata remains empty or `unknown`. Sampling is off by default; when intentionally enabled, use the `sample_transform` argument to redact or transform values before they reach the supplied model.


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
