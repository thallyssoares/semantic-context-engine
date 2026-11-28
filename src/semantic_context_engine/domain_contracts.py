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
)


class SourceCapabilitiesContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ddl: bool = False
    grain_aggregate: bool = False
    relationship_aggregate: bool = False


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


class FormulaContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expression: str | None = None
    recompute_from: list[str] | None = None
    aggregation: Literal["additive", "ratio_of_sums", "non_additive"] | None = None


class ColumnOverrideContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: str | None = None
    family: str | None = None
    description: str | None = None
    limitations: list[str] | None = None
    recompute_from: list[str] | None = None
    formula: FormulaContract | None = None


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


class SourceConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["fake", "custom", "duckdb"]
    storage: StorageConfigContract | None = None
    objects: list[AllowlistedObjectContract] | None = None


class EnrichmentConfigContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query_budget_per_object: StrictInt = Field(default=2, ge=0)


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
    schema_version: Literal[1]
    entities: dict[str, SemanticEntityContract]
    relationships: list[RelationshipRecordContract] = Field(default_factory=list)
    relationship_cache: dict[str, StrictStr] = Field(default_factory=dict)
    semantic_pending: list[StrictStr] = Field(default_factory=list)
