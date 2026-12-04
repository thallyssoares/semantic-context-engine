"""Pydantic contracts for public reports, source capabilities, and overrides."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)


class SourceCapabilitiesContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ddl: bool = False
    grain_aggregate: bool = False
    relationship_aggregate: bool = False
    semistructured_profile: bool = False
    hierarchy_aggregate: bool = False
    relationship_key_transforms: bool = False
    bounded_sampling: bool = False
    column_statistics: bool = False


class SyncReportContract(BaseModel):
    """Stable mapping-shaped report core; stage-specific evidence stays extensible."""

    model_config = ConfigDict(extra="allow", strict=True)
    status: Literal["dry_run", "published", "no_changes", "failed"]
    baseline: str | None = None
    candidate: str | None = None
    added: list[str] = Field(default_factory=list)
    changed: dict[str, list[str]] = Field(default_factory=dict)
    removed: list[str] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)
    failed: dict[str, Any] = Field(default_factory=dict)
    ddl_unavailable: list[dict[str, str]] = Field(default_factory=list)
    override_conflicts: list[dict[str, Any]] = Field(default_factory=list)
    enrichment_diagnostics: list["EnrichmentDiagnosticContract"] = Field(default_factory=list)
    semantic_execution: "SemanticExecutionContract | None" = None


class EnrichmentDiagnosticContract(BaseModel):
    """Safe structured details for a failed semantic compilation stage."""

    model_config = ConfigDict(extra="forbid", strict=True)
    object: StrictStr
    stage: Literal[
        "taxonomy", "families", "synthesis", "grain_correction", "persistence", "unknown_stage"
    ]
    category: Literal[
        "semantic_validation",
        "provider_authentication",
        "provider_configuration",
        "provider_request_rejected",
        "transport_failure",
        "rate_limited",
        "unsupported_structured_output",
        "incomplete_response",
        "structured_output_parse_failure",
        "pydantic_schema_validation_failure",
        "source_failure",
        "storage_failure",
        "internal_error",
    ]
    code: StrictStr
    retryable: StrictBool
    attempts: StrictInt | None = None
    http_status: StrictInt | None = None
    expected_columns: StrictInt | None = None
    classified_columns: StrictInt | None = None
    invalid_count: StrictInt | None = None
    missing_columns: list[StrictStr] = Field(default_factory=list)
    columns: list[StrictStr] = Field(default_factory=list)
    telemetry: dict[str, Any] = Field(default_factory=dict)


class StageExecutionEventContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    object: StrictStr
    stage: Literal[
        "taxonomy",
        "families",
        "synthesis",
        "grain_correction",
        "persistence",
        "relations",
        "publication",
        "unknown_stage",
    ]
    status: Literal["completed", "failed", "skipped", "unattempted"]
    reason: StrictStr | None = None


class SemanticExecutionContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    fail_fast: StrictBool
    stages: list[StageExecutionEventContract] = Field(default_factory=list)


class FormulaContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expression: str | None = None
    recompute_from: list[str] | None = None
    aggregation: Literal["additive", "ratio_of_sums", "non_additive"] | None = None
    # Explicit, ordered formula proposal metadata. Legacy contracts default to
    # unknown/not-checked; operand count is never used to infer an operator.
    operator: Literal["sum", "ratio_of_sums", "unknown"] = "unknown"
    operands: list[StrictStr] = Field(default_factory=list)
    proposal_status: Literal["proposed", "not_proposed"] = "not_proposed"
    schema_status: Literal["valid", "invalid", "not_checked"] = "not_checked"
    coverage_status: Literal["complete", "partial", "measured", "unverified", "not_checked"] = (
        "not_checked"
    )
    numerical_evidence_status: Literal["supported", "contradicted", "not_measured"] = "not_measured"
    approval_status: Literal["approved", "not_approved"] = "not_approved"

    @model_validator(mode="after")
    def validate_operator_arity(self) -> "FormulaContract":
        operands_were_set = "operands" in self.model_fields_set
        refs_were_set = "recompute_from" in self.model_fields_set
        operands = self.operands if operands_were_set else self.recompute_from or []
        if operands_were_set and refs_were_set and self.operands != (self.recompute_from or []):
            raise ValueError("formula operands must preserve recompute_from order")
        effective_operator: str = self.operator
        if effective_operator == "unknown":
            # A human-selected aggregation is an explicit legacy declaration;
            # operand count alone must never supply a missing ratio operator.
            if self.aggregation == "additive":
                effective_operator = "sum"
            elif self.aggregation == "ratio_of_sums":
                effective_operator = "ratio_of_sums"
        expected_aggregation = {
            "sum": "additive",
            "ratio_of_sums": "ratio_of_sums",
        }.get(effective_operator)
        if (
            expected_aggregation is not None
            and self.aggregation is not None
            and self.aggregation != expected_aggregation
        ):
            raise ValueError("formula operator conflicts with aggregation")
        if effective_operator == "sum" and len(operands) != 1:
            raise ValueError("sum formula operator requires exactly one ordered operand")
        if effective_operator == "ratio_of_sums" and len(operands) != 2:
            raise ValueError("ratio_of_sums requires exactly two ordered operands")
        return self


class ColumnOverrideContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: str | None = None
    family: str | None = None
    description: str | None = None
    limitations: list[str] | None = None
    recompute_from: list[str] | None = None
    formula: FormulaContract | None = None

    @model_validator(mode="after")
    def validate_formula_reference_consistency(self) -> "ColumnOverrideContract":
        if self.formula is None or self.recompute_from is None:
            return self
        formula_refs_were_set = (
            "operands" in self.formula.model_fields_set
            or "recompute_from" in self.formula.model_fields_set
        )
        if not formula_refs_were_set:
            return self
        formula_refs = (
            self.formula.operands
            if "operands" in self.formula.model_fields_set
            else self.formula.recompute_from or []
        )
        if self.recompute_from != formula_refs:
            raise ValueError("column and formula operands must preserve the same order")
        return self


class ObjectOverrideContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: str | None = None
    family: str | None = None
    description: str | None = None
    time_column: str | None = None
    grain: list[str] | None = None
    limitations: list[str] | None = None
    columns: dict[str, ColumnOverrideContract] = Field(default_factory=dict)


class RelationshipOverrideContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    type: Literal["join", "temporal", "lineage", "forbidden"]
    source: str
    target: str
    source_columns: list[str]
    target_columns: list[str]
    reason: str | None = None
    human_note: str | None = None


class OverrideDocumentContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[1]
    relationships: list[RelationshipOverrideContract]
    objects: dict[str, ObjectOverrideContract] = Field(default_factory=dict)
    entities: dict[str, ObjectOverrideContract] = Field(default_factory=dict)
    reviewer: str | None = None


class StorageConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    uri: StrictStr
    type: StrictStr | None = None


class AllowlistedObjectContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: StrictStr
    fqn: StrictStr
    description: StrictStr | None = None
    hint: StrictStr | None = None
    json_profiles: list["JsonProfilePolicyContract"] = Field(default_factory=list, max_length=4)
    discriminator_profiles: list["DiscriminatorProfilePolicyContract"] = Field(
        default_factory=list, max_length=8
    )
    hierarchy_columns: list[StrictStr] = Field(default_factory=list, max_length=32)


class DiscriminatorProfilePolicyContract(BaseModel):
    """Opt-in approved scalar slices for aggregate coverage and grain evidence."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    column: StrictStr
    approved_values: list[StrictStr] = Field(min_length=1, max_length=16)


class JsonProfilePolicyContract(BaseModel):
    """Opt-in, bounded JSON-key profiling policy for one object."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    column: StrictStr
    discriminator_column: StrictStr
    approved_values: list[StrictStr] = Field(min_length=1, max_length=16)
    max_keys: StrictInt = Field(default=64, ge=1, le=256)
    max_depth: StrictInt = Field(default=1, ge=1, le=4)


class SourceConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["fake", "custom", "duckdb"]
    storage: StorageConfigContract | None = None
    objects: list[AllowlistedObjectContract] | None = None


class SamplingConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: StrictBool = False
    mode: Literal["rows", "distinct"] = "rows"
    max_rows_per_object: StrictInt = Field(default=5, ge=0, le=100)
    max_values_per_column: StrictInt = Field(default=5, ge=0, le=100)
    max_payload_bytes: StrictInt = Field(default=8192, ge=0, le=65536)
    max_value_bytes: StrictInt = Field(default=256, ge=1, le=4096)
    max_queries_per_run: StrictInt = Field(default=0, ge=0, le=100)
    allowed_columns: dict[str, list[StrictStr]] = Field(default_factory=dict)


class ProfilingConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: StrictBool = False
    max_queries_per_run: StrictInt = Field(default=0, ge=0, le=100)
    allowed_columns: dict[str, list[StrictStr]] = Field(default_factory=dict)


class EnrichmentConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query_budget_per_object: StrictInt = Field(default=2, ge=0)
    hierarchy_query_budget_per_object: StrictInt = Field(default=0, ge=0, le=64)
    formula_query_budget_per_object: StrictInt = Field(default=4, ge=0, le=64)
    discriminator_query_budget_per_object: StrictInt = Field(default=0, ge=0, le=64)
    profiling: ProfilingConfigContract = Field(default_factory=ProfilingConfigContract)
    sampling: SamplingConfigContract = Field(default_factory=SamplingConfigContract)


class RelationsConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    min_match_rate: StrictInt | StrictFloat = Field(default=0.5, ge=0, le=1)
    query_budget_per_pair: StrictInt = Field(default=1, ge=0)
    max_pairs_per_run: StrictInt = Field(default=50, ge=0)


class SemanticConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    namespace: StrictStr
    source: SourceConfigContract
    storage: StorageConfigContract | None = None
    objects: list[AllowlistedObjectContract] | None = None
    enrichment: EnrichmentConfigContract = Field(default_factory=EnrichmentConfigContract)
    relations: RelationsConfigContract = Field(default_factory=RelationsConfigContract)


class SemanticColumnContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr
    family: StrictStr
    role: StrictStr
    description: StrictStr
    recompute_from: list[StrictStr]
    evidence: StrictStr
    recompute_candidates: list[list[StrictStr]] = Field(default_factory=list)
    formula_choice_status: StrictStr | None = None
    formula_candidate_evidence: dict[str, Any] = Field(default_factory=dict)
    formula_proposals: list[FormulaContract] = Field(default_factory=list)


class SemanticEntityContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: StrictStr
    description: StrictStr
    synonyms: list[StrictStr]
    grain: list[StrictStr]
    grain_check: dict[str, Any]
    time_column: StrictStr | None
    columns: list[SemanticColumnContract]
    families: dict[str, list[StrictStr]]
    limitations: list[StrictStr]
    status: StrictStr
    provenance: dict[str, StrictStr]
    hierarchies: list[list[StrictStr]] = Field(default_factory=list)
    hierarchy_evidence: list[dict[str, Any]] = Field(default_factory=list)
    formula_coverage: list[dict[str, Any]] = Field(default_factory=list)
    discriminator_grain_evidence: list[dict[str, Any]] = Field(default_factory=list)
    temporal_conflicts: list[dict[str, StrictStr]] = Field(default_factory=list)


class RelationshipRecordContract(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    id: StrictStr | None = None
    type: StrictStr | None = None
    source: StrictStr
    target: StrictStr
    source_keys: list[StrictStr] | None = None
    target_keys: list[StrictStr] | None = None
    source_columns: list[StrictStr] | None = None
    target_columns: list[StrictStr] | None = None
    verdict: StrictStr
    served: StrictBool
    metrics: dict[str, Any] = Field(default_factory=dict)
    caution: StrictStr = ""
    candidate_id: StrictStr | None = None


class RelationshipWorkContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    signature: StrictStr
    state: Literal["pending", "completed", "blocked", "retryable"]


class RelationshipMetricsContract(BaseModel):
    model_config = ConfigDict(extra="allow")
    source_match_rate: float
    target_match_rate: float
    fanout: float
    source_fanout: float
    target_fanout: float
    cardinality: Literal["1:1", "N:1", "1:N", "N:N", "unknown"]
    normalization_collision: bool = False


class SemanticArtifactContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[1, 2]
    entities: dict[str, SemanticEntityContract]
    relationships: list[RelationshipRecordContract] = Field(default_factory=list)
    relationship_cache: dict[str, StrictStr] = Field(default_factory=dict)
    relationship_work: dict[str, RelationshipWorkContract] = Field(default_factory=dict)
    relation_pair_cursor: StrictStr | None = None
    semantic_pending: list[StrictStr] = Field(default_factory=list)
    relationship_semantic_signatures: dict[StrictStr, StrictStr] = Field(default_factory=dict)
    relationship_provenance: dict[StrictStr, StrictStr] = Field(default_factory=dict)
