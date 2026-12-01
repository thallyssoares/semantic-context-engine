from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional, Set, Tuple


# ReviewStatus enum
class ReviewStatus(str, Enum):
    proposed = "proposed"
    verified = "verified"
    rejected = "rejected"
    deprecated = "deprecated"


# RelationshipType enum (includes forbidden)
class RelationshipType(str, Enum):
    # Enum members intentionally shadow str.join; preserve the existing public member.
    join = "join"  # type: ignore[assignment]
    temporal = "temporal"
    lineage = "lineage"
    forbidden = "forbidden"


# ColumnMeta: nome, tipo, nullable, comentário
class ColumnMeta:
    __slots__ = ("name", "data_type", "nullable", "comment")

    def __init__(
        self,
        name: str,
        data_type: str,
        nullable: bool = True,
        comment: Optional[str] = None,
    ):
        self.name = name
        self.data_type = data_type
        self.nullable = nullable
        self.comment = comment

    def __eq__(self, other):
        if not isinstance(other, ColumnMeta):
            return NotImplemented
        return (
            self.name == other.name
            and self.data_type == other.data_type
            and self.nullable == other.nullable
            and self.comment == other.comment
        )

    def __hash__(self):
        return hash((self.name, self.data_type, self.nullable, self.comment))

    def __repr__(self):
        return f"ColumnMeta({self.name!r}, {self.data_type!r})"


# VariantKey: para perfil VARIANT opt-in
class VariantKey:
    __slots__ = ("column", "discriminator", "key", "value_type", "rows", "present", "status")

    def __init__(
        self,
        column: str,
        discriminator: str,
        key: str,
        value_type: str,
        rows: int | None = None,
        present: int | None = None,
        status: str = "complete",
    ):
        self.column = column
        self.discriminator = discriminator
        self.key = key
        self.value_type = value_type
        self.rows = rows
        self.present = present
        self.status = status

    def __getitem__(self, name: str) -> str:
        """Keep the historical mapping-style read access for variant metadata."""
        if name not in {
            "column",
            "discriminator",
            "key",
            "value_type",
            "rows",
            "present",
            "status",
        }:
            raise KeyError(name)
        return getattr(self, name)

    def __eq__(self, other):
        if not isinstance(other, VariantKey):
            return NotImplemented
        return (
            self.column == other.column
            and self.discriminator == other.discriminator
            and self.key == other.key
            and self.value_type == other.value_type
            and self.rows == other.rows
            and self.present == other.present
            and self.status == other.status
        )

    def __hash__(self):
        return hash(
            (
                self.column,
                self.discriminator,
                self.key,
                self.value_type,
                self.rows,
                self.present,
                self.status,
            )
        )

    def __repr__(self):
        return f"VariantKey({self.column!r}, {self.discriminator!r})"


# ObjectSnapshot: contrato observável (spec §5.5)
class ObjectSnapshot:
    __slots__ = (
        "key",
        "fqn",
        "object_type",
        "description",
        "hint",
        "table_comment",
        "columns",
        "ddl_canonical",
        "ddl_raw",
        "ddl_error",
        "dependencies",
        "variant_keys",
        "declared_constraints",
        "fingerprint",
        "discovered_at",
    )

    def __init__(
        self,
        key: str,
        fqn: str,
        object_type: str,
        description: Optional[str] = None,
        hint: Optional[str] = None,
        table_comment: Optional[str] = None,
        columns: Optional[Dict[str, ColumnMeta]] = None,
        ddl_canonical: str = "",
        ddl_raw: str = "",
        ddl_error: Optional[str] = None,
        dependencies: Optional[Set[str]] = None,
        variant_keys: Optional[List[VariantKey]] = None,
        declared_constraints: Optional[List[dict]] = None,
        fingerprint: str = "",
        discovered_at: str = "",
    ):
        self.key = key
        self.fqn = fqn
        self.object_type = object_type
        self.description = description
        self.hint = hint
        self.table_comment = table_comment
        self.columns = columns if columns is not None else {}
        self.ddl_canonical = ddl_canonical
        self.ddl_raw = ddl_raw
        self.ddl_error = ddl_error
        self.dependencies = dependencies if dependencies is not None else set()
        self.variant_keys = variant_keys if variant_keys is not None else []
        self.declared_constraints = declared_constraints if declared_constraints is not None else []
        self.fingerprint = fingerprint
        self.discovered_at = discovered_at

    def __eq__(self, other):
        if not isinstance(other, ObjectSnapshot):
            return NotImplemented
        return (
            self.key == other.key
            and self.fqn == other.fqn
            and self.object_type == other.object_type
            and self.description == other.description
            and self.hint == other.hint
            and self.table_comment == other.table_comment
            and self.columns == other.columns
            and self.ddl_canonical == other.ddl_canonical
            and self.declared_constraints == other.declared_constraints
            and self.fingerprint == other.fingerprint
        )

    def __hash__(self):
        return hash((self.key, self.fqn, self.object_type, self.fingerprint))

    def __repr__(self):
        return f"ObjectSnapshot({self.key!r}, {self.fqn!r})"


# StructuralSnapshot: conjunto imutável de ObjectSnapshots
class StructuralSnapshot:
    __slots__ = ("version", "published_at", "objects", "discovered_order")

    def __init__(
        self,
        version: str,
        published_at: Optional[str] = None,
        objects: Optional[Dict[str, ObjectSnapshot]] = None,
        discovered_order: Optional[Tuple[str, ...]] = None,
    ):
        self.version = version
        self.published_at = published_at
        self.objects = objects if objects is not None else {}
        self.discovered_order = discovered_order if discovered_order is not None else tuple()

    def __eq__(self, other):
        if not isinstance(other, StructuralSnapshot):
            return NotImplemented
        return (
            self.version == other.version
            and self.published_at == other.published_at
            and self.objects == other.objects
            and self.discovered_order == other.discovered_order
        )

    def __repr__(self):
        return f"StructuralSnapshot(v={self.version}, n={len(self.objects)})"


# Override models (sem pydantic)
class RelationshipOverride:
    __slots__ = (
        "id",
        "type",
        "source",
        "target",
        "source_columns",
        "target_columns",
        "reason",
    )

    def __init__(
        self,
        id: str,
        type: RelationshipType,
        source: str,
        target: str,
        source_columns: List[str],
        target_columns: List[str],
        reason: str,
    ):
        self.id = id
        self.type = type
        self.source = source
        self.target = target
        self.source_columns = source_columns
        self.target_columns = target_columns
        self.reason = reason

    def __eq__(self, other):
        if not isinstance(other, RelationshipOverride):
            return NotImplemented
        return (
            self.id == other.id
            and self.type == other.type
            and self.source == other.source
            and self.target == other.target
            and self.source_columns == other.source_columns
            and self.target_columns == other.target_columns
            and self.reason == other.reason
        )


class Overrides:
    def __init__(self, relationships: Optional[Dict[str, RelationshipOverride]] = None):
        self.relationships = relationships if relationships is not None else {}

    def add(self, override: RelationshipOverride) -> None:
        self.relationships[override.id] = override

    def get(self, override_id: str):
        return self.relationships.get(override_id)
