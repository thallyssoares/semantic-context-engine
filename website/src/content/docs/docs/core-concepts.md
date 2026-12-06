---
title: Core concepts
---

## Structural cycle

SCE inspects allowlisted source metadata and maintains structural fingerprints. Unchanged syncs can reuse prior enrichment; data changes that do not alter metadata fingerprints are not detected automatically. Use `recompile=True` to refresh object-level semantic enrichment and `recompute_relations=True` separately when relationship evidence needs revalidation.

### Structural compilation

1. **Allowlisted objects**: The config `objects` list selects which source objects can be described. The adapter discovers columns within each configured object; value sampling uses a separate per-column allowlist. These allowlists are not authorization controls.
2. **Structural metadata**: Metadata includes columns, types, DDL, constraints and, when enabled, bounded JSON key/type evidence. This structural evidence contributes to the fingerprint. Sampling and profiling policies are recorded separately in provenance.
3. **Optional enrichment**: A `StructuredLLM` may be injected via `enrichment_llm=` or `llm=` to propose descriptions, roles and formulas. Optional hierarchy inference uses deterministic, bounded checks; runtime exposes only paths supported by verified, non-vacuous evidence.
4. **Relationship evidence**: Directional join metrics are computed for declared relationships. Fanout warnings and aggregate metrics are directional: they describe join behavior, not measure additivity or safe aggregation.

Explore the [offline synthetic demo](https://github.com/thallyssoares/semantic-context-engine/blob/main/examples/demo/run_vertical.py) for a reproducible example.

## Semantic proposals

Semantic proposals are optional model-generated suggestions that are **not** approved executable SQL. Each proposal preserves operand order and distinguishes the proposed operator, schema checks, slice coverage, numerical evidence, and human approval status.

### Proposal stages

- **Column role proposal**: Supported roles include `dimension`, `id`, `date`, `additive_measure`, `non_additive_measure`, `flag`, `text` and `technical`. Arbitrary role strings fail schema validation.
- **Formula proposal**: Proposes operators (e.g., `unknown`, `ratio_of_sums`). A two-operand legacy proposal has operator `unknown`; it is never promoted to `ratio_of_sums` by operand count alone.
- **Human approval**: Generated formula proposals are **not** executable SQL and are not approval. Runtime formula expressions come only from the restricted, schema-validated human override contract.

Consult the [consumer guide](https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md) for proposal statuses and limitations.

## Grain and column roles

The grain of a semantic entity is the finest-grained grouping at which all stated facts are individually true. The core provides grain evidence but does not establish a consumer's target grain.

### Column role classification

During semantic enrichment, a model can propose column roles: `dimension`, `id`, `date`, `additive_measure`, `non_additive_measure`, `flag`, `text` or `technical`. Schema validation rejects arbitrary role strings before semantic compilation.

### Grain evidence vs consumer grain

Grain checks compare row and distinct-key counts for a proposed grain. Relationship direction and key coverage separately inform conditional guidance for measures. Neither establishes the consumer's target grain or a safe pre-aggregation operation. Consumers must confirm the intended grain and formula.

## Directional evidence & fanout

Relationship fanout warnings and aggregate metrics are directional: they describe join behavior, not measure additivity or safe aggregation. The core exposes fanout metrics and directional join evidence without recommending generic pre-aggregation. Measures must be checked individually and ratios recomputed from additive operands. Many-to-many joins receive no generic hint.

### Fanout example

Matching multiple rows across a join can repeat values. The system reports directional metrics but does **not** certify measure additivity or recommend generic pre-aggregation. See the offline synthetic demo for example metrics.

## Uncertainty and human precedence

Records distinguish evidence from uncertainty and human-authored override reasons. Model-authored relationship prose can be unverified; if prose conflicts with structured verdicts, directional metrics, human overrides or `aggregation_safety`, the structured fields control.

### Temporal conflicts

Structural date/time types, the proposed column roles, and the selected `time_column` may disagree. These are review signals, not automatic role rewrites; runtime continues to honor valid human overrides and marks the affected conflict.

### Legacy records

Legacy records containing `cuidado` without annotation provenance are labeled `indeterminate`: older versions may have concatenated model prose with deterministic warnings, so runtime preserves the alert but cannot establish its origin. Human override reasons remain identified as human-authored.

## Synthetic example — target repetition in join

In the repository's synthetic retail example, a naive sales-to-monthly-target join **repeats target records**: the sum of targets after the join is **700**, while the independently computed reference total (without join multiplication) is **400**. This is the fixture from `examples/demo/run_vertical.py`, lines 206–214.

### Reference vs naive join

- **Reference (400)**: Independently computed sum of monthly targets (`150 + 250 = 400`). This is the reference sum without join replication.
- **Naive join (700)**: When the sales table is joined to `monthly_targets`, target records are repeated. The sum of targets after the join is **700** (e.g., `150 + 150 + 150 + 250` pattern depending on join key matches).

### Key points

- Valid SQL is not necessarily a valid business answer.
- The **700** figure is the sum of targets *after* join replication — it is **not** a claim that SCE corrects the query or that 700 is a "revenue sum".
- The **400** figure is the independently computed reference total *without* join multiplication.
- SCE exposes measured join behavior and uncertainty. It does **not** certify measure additivity, business formulas, or a generic pre-aggregation strategy.
- A separate revenue total of 400 exists in the data but is **not** the measure reported in the join comparison fixture.

Actual fixture data and query texts are available in `examples/demo/run_vertical.py` lines 206–214.
