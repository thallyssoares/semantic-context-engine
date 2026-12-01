# Core models (canonical - imported directly from semantic_context_engine.models)
from semantic_context_engine.models import (
    ColumnMeta,
    ObjectSnapshot,
    StructuralSnapshot,
    VariantKey,
    RelationshipType,
    ReviewStatus,
    Overrides,
    RelationshipOverride,
)

# Engine and source
from semantic_context_engine.engine import SemanticEngine
from semantic_context_engine.sources.base import (
    Source,
    SourceCapabilities,
    GrainAggregateSource,
    RelationshipAggregateSource,
    MeteredRelationshipAggregateSource,
    SemistructuredProfileSource,
    BoundedSamplingSource,
    ColumnStatisticsSource,
)
from semantic_context_engine.enrichment import (
    StructuredLLM,
    DeterministicFakeLLM,
    EntitySemantic,
)
from semantic_context_engine.integrations.langchain import LangChainStructuredLLM

# Registry and storage
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import (
    LocalStorage,
    MemoryStorage,
    StorageProtocol,
    storage_from_uri,
)
from semantic_context_engine.runtime import RuntimeView
from semantic_context_engine.domain_contracts import (
    SourceCapabilitiesContract,
    SyncReportContract,
    OverrideDocumentContract,
    JsonProfilePolicyContract,
)
from semantic_context_engine.errors import (
    SemanticContextError,
    ValidationError,
    ConfigurationError,
    UnsupportedSnapshotVersionError,
    SnapshotValidationError,
    PublicationConflictError,
    SourceError,
    StorageError,
    ProviderError,
    UnsupportedCapabilityError,
    AggregateQueryBudgetExceeded,
    AggregateQueryExecutionError,
)
from semantic_context_engine.integration import append_tool_instructions
from semantic_context_engine.normalization import (
    normalize_object_metadata,
    compute_fingerprint,
)
from semantic_context_engine.diff import diff_structural


def load_view(
    storage,
    namespace: str,
    ttl_seconds: int = 600,
    *,
    scope=None,
    payload_budget_bytes: int = 65536,
) -> RuntimeView:
    """Construct a source/LLM-independent, read-only runtime catalog view."""
    return RuntimeView.from_storage(
        storage,
        namespace,
        ttl_seconds=ttl_seconds,
        scope=scope,
        payload_budget_bytes=payload_budget_bytes,
    )


__all__ = [
    "SemanticEngine",
    "Source",
    "SourceCapabilities",
    "GrainAggregateSource",
    "RelationshipAggregateSource",
    "MeteredRelationshipAggregateSource",
    "SemistructuredProfileSource",
    "BoundedSamplingSource",
    "ColumnStatisticsSource",
    "StructuredLLM",
    "DeterministicFakeLLM",
    "LangChainStructuredLLM",
    "EntitySemantic",
    "Registry",
    "LocalStorage",
    "MemoryStorage",
    "StorageProtocol",
    "storage_from_uri",
    "RuntimeView",
    "SourceCapabilitiesContract",
    "SyncReportContract",
    "OverrideDocumentContract",
    "JsonProfilePolicyContract",
    "SemanticContextError",
    "ValidationError",
    "ConfigurationError",
    "UnsupportedSnapshotVersionError",
    "SnapshotValidationError",
    "PublicationConflictError",
    "SourceError",
    "StorageError",
    "ProviderError",
    "UnsupportedCapabilityError",
    "AggregateQueryBudgetExceeded",
    "AggregateQueryExecutionError",
    "append_tool_instructions",
    "load_view",
    "ObjectSnapshot",
    "StructuralSnapshot",
    "ColumnMeta",
    "VariantKey",
    "RelationshipType",
    "ReviewStatus",
    "Overrides",
    "RelationshipOverride",
    "normalize_object_metadata",
    "compute_fingerprint",
    "diff_structural",
]
