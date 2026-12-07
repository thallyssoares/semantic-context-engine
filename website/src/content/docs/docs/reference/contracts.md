---
title: Snapshot and metadata contracts
description: Core structural and relationship data models exported by the package.
---

# Snapshot and metadata contracts

The wheel exports Pydantic models for persisted and exchanged catalog state. Important constructors include:

- `ColumnMeta(name, data_type, nullable=True, comment=None)`
- `ObjectSnapshot(key, fqn, object_type, description=None, hint=None, table_comment=None, columns=None, ddl_canonical="", ddl_raw="", ddl_error=None, dependencies=None, variant_keys=None, declared_constraints=None, fingerprint="", discovered_at="")`
- `StructuralSnapshot(version, published_at=None, objects=None, discovered_order=None)`
- `VariantKey(column, discriminator, key, value_type, rows=None, present=None, status="complete")`
- `RelationshipOverride(id, type, source, target, source_columns, target_columns, reason)`
- `Overrides(relationships=None)`

`RelationshipType` and `ReviewStatus` are enums. The exact model validation rules and serialization are defined by the installed wheel; invalid values raise `ValidationError` or the domain-specific validation error. Do not hand-author persisted JSON without validating it through the public model/registry APIs.
