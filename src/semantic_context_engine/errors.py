"""Stable, actionable domain exceptions for public error boundaries."""


class SemanticContextError(Exception):
    """Base class for errors callers may handle without inspecting internals."""


class ValidationError(SemanticContextError, ValueError):
    """Input or persisted domain data failed validation."""


class UnsupportedSnapshotVersionError(ValidationError):
    """A persisted structural artifact uses an unsupported schema version."""


class SnapshotValidationError(ValidationError):
    """A structural artifact is malformed or contains unknown fields."""


class PublicationConflictError(SemanticContextError, RuntimeError):
    """A compare-and-swap publication lost a concurrent update race."""


class SourceError(SemanticContextError, RuntimeError):
    """A source adapter failed while reading authorized metadata or aggregates."""


class StorageError(SemanticContextError, RuntimeError):
    """A storage backend failed while reading or persisting catalog artifacts."""


class ProviderError(SemanticContextError, RuntimeError):
    """An optional semantic provider failed to return usable output."""


class ProviderPermanentError(ProviderError):
    """Provider configuration, authentication, or request cannot be retried."""


class ProviderTransientError(ProviderError):
    """Provider transport or service error may succeed on a bounded retry."""


class UnsupportedCapabilityError(SemanticContextError, RuntimeError):
    """A requested operation is not supported by the configured source."""


class AggregateQueryBudgetExceeded(SemanticContextError, RuntimeError):
    """A source cannot complete an aggregate result within its statement budget."""


class AggregateQueryExecutionError(SemanticContextError, RuntimeError):
    """A metered source failed after executing a known number of statements."""

    def __init__(self, executed_count: int) -> None:
        if isinstance(executed_count, bool) or not isinstance(executed_count, int):
            raise TypeError("executed_count must be an integer")
        if executed_count < 0:
            raise ValueError("executed_count must not be negative")
        self.executed_count = executed_count
        super().__init__("Aggregate relationship validation failed after execution")


def safe_error_label(exc: BaseException) -> str:
    """Return a non-sensitive, stable label for consumer-facing diagnostics."""
    labels = (
        (UnsupportedCapabilityError, "unsupported_capability"),
        (SourceError, "source_unavailable"),
        (StorageError, "storage_unavailable"),
        (ProviderError, "provider_failed"),
        (UnsupportedSnapshotVersionError, "unsupported_snapshot_version"),
        (SnapshotValidationError, "invalid_snapshot"),
        (PublicationConflictError, "publication_conflict"),
        (ConfigurationError, "invalid_configuration"),
        (ValidationError, "validation_failed"),
    )
    for error_type, label in labels:
        if isinstance(exc, error_type):
            return label
    # Validation failures from Pydantic and the domain's pure validators often
    # carry the offending column/value in their message. Keep the category
    # useful without reflecting that untrusted detail into reports.
    if isinstance(exc, ValueError):
        return "validation_failed"
    return "operation_failed"


__all__ = [
    "SemanticContextError",
    "ValidationError",
    "UnsupportedSnapshotVersionError",
    "SnapshotValidationError",
    "PublicationConflictError",
    "SourceError",
    "StorageError",
    "ProviderError",
    "ProviderPermanentError",
    "ProviderTransientError",
    "UnsupportedCapabilityError",
    "AggregateQueryBudgetExceeded",
    "AggregateQueryExecutionError",
    "ConfigurationError",
    "safe_error_label",
]


class ConfigurationError(ValidationError):
    """Configuration input failed validation."""
