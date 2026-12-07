---
title: Source capabilities
description: Capability contracts for source adapters.
---

# Source capabilities

**Imports:** `Source`, `SourceCapabilities`, `GrainAggregateSource`, `RelationshipAggregateSource`, `MeteredRelationshipAggregateSource`, `SemistructuredProfileSource`, `BoundedSamplingSource`, and `ColumnStatisticsSource` from `semantic_context_engine`.

`SourceCapabilities` is constructed with keyword booleans: `ddl`, `grain_aggregate`, `relationship_aggregate`, `semistructured_profile`, `hierarchy_aggregate`, `relationship_key_transforms`, `bounded_sampling`, and `column_statistics` (all default `False`). Capability protocols describe the optional operations a connector can implement.

The engine checks declared/implemented capability before using an optional source operation. Unsupported work raises `UnsupportedCapabilityError`; connector execution failures surface as `SourceError` or a more specific query error. These interfaces are extension contracts, not implementations.
