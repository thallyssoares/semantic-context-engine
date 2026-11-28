# Core models (canonical - imported directly from semantic_layer.models)
from semantic_layer.models import (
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
from semantic_layer.config import SemanticEngine
from semantic_layer.sources.base import Source
from semantic_layer.enrichment import StructuredLLM, DeterministicFakeLLM, EntitySemantic

# Registry and storage
from semantic_layer.registry import Registry, LocalStorage
from semantic_layer.runtime import RuntimeView
from semantic_layer.integration import append_tool_instructions


def load_view(storage, namespace: str, ttl_seconds: int = 600) -> RuntimeView:
    """Construct a source/LLM-independent, read-only runtime catalog view."""
    return RuntimeView.from_storage(storage, namespace, ttl_seconds=ttl_seconds)

# Public API functions
from semantic_layer.normalization import normalize_object_metadata, compute_fingerprint
from semantic_layer.diff import diff_structural, diff_from_raw

# Ensure from semantic_layer imports work
from semantic_layer import (
    SemanticEngine,
    Source,
    Registry,
    LocalStorage,
    ObjectSnapshot,
    StructuralSnapshot,
    ColumnMeta,
    VariantKey,
)

__all__ = [
    'SemanticEngine',
    'Source',
    'StructuredLLM',
    'DeterministicFakeLLM',
    'EntitySemantic',
    'Registry',
    'LocalStorage',
    'RuntimeView',
    'append_tool_instructions',
    'load_view',
    'ObjectSnapshot',
    'StructuralSnapshot',
    'ColumnMeta',
    'VariantKey',
    'RelationshipType',
    'ReviewStatus',
    'Overrides',
    'RelationshipOverride',
    'normalize_object_metadata',
    'compute_fingerprint',
    'diff_structural',
    'diff_from_raw',
]
