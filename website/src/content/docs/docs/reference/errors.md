---
title: Errors
description: Public exception hierarchy and failure boundaries.
---

# Errors

The package exports `SemanticContextError` and specialized errors for configuration, validation, unsupported snapshot versions, snapshot validation, publication conflicts, source, storage, provider, unsupported capabilities, and aggregate query budgets/execution.

Catch a specific error when the caller can respond differently; otherwise catch the common `SemanticContextError` at the application boundary. `PublicationConflictError` indicates a failed concurrency precondition and should not be retried blindly without re-reading state. `UnsupportedCapabilityError` means the selected source cannot perform the requested operation. `AggregateQueryBudgetExceeded` and `AggregateQueryExecutionError` identify query-budget or source query failures.

Error classes and handling are documented for the 0.3.0a1 wheel only; messages may include implementation details and are not stable identifiers.
