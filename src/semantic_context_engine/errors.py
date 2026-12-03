"""Stable, actionable domain exceptions for public error boundaries."""

from __future__ import annotations

from typing import Any


class SemanticContextError(Exception):
    """Base class for errors callers may handle without inspecting internals."""


class ValidationError(SemanticContextError, ValueError):
    """Input or persisted domain data failed validation."""


SEMANTIC_DIAGNOSTIC_CODES = frozenset(
    {
        "missing_columns",
        "unknown_column",
        "duplicate_column",
        "invalid_role",
        "empty_family",
        "invalid_formula_reference",
        "duplicate_formula_operand",
        "invalid_grain_reference",
        "invalid_temporal_reference",
        "sample_persistence_violation",
        "empty_taxonomy_description",
        "invalid_column_field",
        "invalid_recompute_reference",
        "invalid_synthesis_field",
        "semantic_contract_violation",
    }
)


class SemanticValidationError(ValidationError):
    """A model response was schema-valid but violated a semantic contract.

    Only allowlisted codes and references already known from structural
    metadata are exposed. Provider-controlled values are never retained.
    """

    def __init__(
        self,
        stage: str,
        code: str,
        *,
        known_columns: tuple[str, ...] | list[str] = (),
        references: tuple[str, ...] | list[str] = (),
        expected_columns: int | None = None,
        classified_columns: int | None = None,
        invalid_count: int | None = None,
    ) -> None:
        if stage not in {
            "taxonomy",
            "families",
            "synthesis",
            "grain_correction",
            "persistence",
            "unknown_stage",
        }:
            stage = "unknown_stage"
        if code not in SEMANTIC_DIAGNOSTIC_CODES:
            code = "semantic_contract_violation"
        safe_columns = set(known_columns)
        safe_refs = sorted({ref for ref in references if ref in safe_columns})[:64]
        self.stage = stage
        self.code = code
        self.retryable = False
        self.details: dict[str, Any] = {}
        if (
            isinstance(expected_columns, int)
            and not isinstance(expected_columns, bool)
            and 0 <= expected_columns <= 100_000
        ):
            self.details["expected_columns"] = expected_columns
        if (
            isinstance(classified_columns, int)
            and not isinstance(classified_columns, bool)
            and 0 <= classified_columns <= 100_000
        ):
            self.details["classified_columns"] = classified_columns
        if (
            isinstance(invalid_count, int)
            and not isinstance(invalid_count, bool)
            and 0 <= invalid_count <= 100_000
        ):
            self.details["invalid_count"] = invalid_count
        if safe_refs:
            field = "missing_columns" if code == "missing_columns" else "columns"
            self.details[field] = safe_refs
        # The exception text is fixed and safe; callers must use the typed
        # attributes for actionable diagnostics instead of parsing messages.
        super().__init__("Semantic output violated a contract")

    def to_diagnostic(self, object_key: str) -> dict[str, Any]:
        return {
            "object": object_key,
            "stage": self.stage,
            "category": "semantic_validation",
            "code": self.code,
            **self.details,
            "retryable": False,
        }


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


class ProviderDiagnosticError(ProviderError):
    """Sanitized provider/bridge failure metadata with no raw exception text."""

    _CATEGORIES = frozenset(
        {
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
        }
    )
    _CODES = frozenset(
        {
            "authentication_rejected",
            "configuration_rejected",
            "request_rejected",
            "http_4xx",
            "http_5xx",
            "rate_limited",
            "timeout",
            "transport_error",
            "structured_output_unsupported",
            "response_incomplete",
            "response_parse_failed",
            "schema_validation_failed",
            "provider_invocation_failed",
            "unexpected_provider_error",
        }
    )

    def __init__(
        self,
        stage: str,
        category: str,
        code: str,
        *,
        retryable: bool,
        attempts: int | None = None,
        http_status: int | None = None,
    ) -> None:
        self.stage = (
            stage
            if stage in {"taxonomy", "families", "synthesis", "grain_correction", "relations"}
            else "unknown_stage"
        )
        self.category = category if category in self._CATEGORIES else "internal_error"
        self.code = code if code in self._CODES else "unexpected_provider_error"
        self.retryable = retryable if isinstance(retryable, bool) else False
        self.attempts = (
            attempts
            if isinstance(attempts, int) and not isinstance(attempts, bool) and 0 <= attempts <= 10
            else None
        )
        self.http_status = (
            http_status
            if isinstance(http_status, int)
            and not isinstance(http_status, bool)
            and 100 <= http_status <= 599
            else None
        )
        super().__init__("Structured provider operation failed")

    def to_diagnostic(self, object_key: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "object": object_key,
            "stage": self.stage,
            "category": self.category,
            "code": self.code,
            "retryable": self.retryable,
        }
        if self.attempts is not None:
            result["attempts"] = self.attempts
        if self.http_status is not None:
            result["http_status"] = self.http_status
        return result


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
    "ProviderDiagnosticError",
    "ProviderPermanentError",
    "ProviderTransientError",
    "UnsupportedCapabilityError",
    "AggregateQueryBudgetExceeded",
    "AggregateQueryExecutionError",
    "ConfigurationError",
    "safe_error_label",
    "SemanticValidationError",
]


class ConfigurationError(ValidationError):
    """Configuration input failed validation."""
