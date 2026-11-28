"""Validated serialized artifact contracts and explicit alpha migration policy."""

from __future__ import annotations

from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError as PydanticValidationError,
)

from semantic_context_engine.errors import (
    SnapshotValidationError,
    UnsupportedSnapshotVersionError,
)


class ColumnArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str
    data_type: str
    nullable: bool = True
    comment: str | None = None


class ObjectArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str
    fqn: str
    object_type: str
    description: str | None = None
    hint: str | None = None
    table_comment: str | None = None
    columns: dict[str, ColumnArtifact]
    ddl_canonical: str
    ddl_raw: str = ""
    ddl_error: str | None = None
    dependencies: list[str] = Field(default_factory=list)
    variant_keys: list[dict[str, Any]] = Field(default_factory=list)
    declared_constraints: list[dict[str, Any]] = Field(default_factory=list)
    fingerprint: str
    discovered_at: str = ""


class StructuralArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: int = 1
    version: str
    published_at: str | None = None
    objects: dict[str, ObjectArtifact]
    discovered_order: list[str] = Field(default_factory=list)


def validate_structural_artifact(data: dict[str, Any]) -> StructuralArtifact:
    """Validate schema v1; explicitly migrate the documented pre-version alpha shape.

    Missing schema_version is the only legacy signal supported. That shape is
    validated and defaulted in memory; persisted bytes are never rewritten here.
    Unknown versions/fields fail closed.
    """
    if not isinstance(data, dict):
        raise SnapshotValidationError("Structural artifact must be a JSON object")
    version = data.get("schema_version", 0)
    if type(version) is not int or version not in (0, 1):
        raise UnsupportedSnapshotVersionError(
            f"Unsupported structural snapshot schema_version {version!r}; export and rebuild with a supported release"
        )
    normalized = dict(data)
    if version == 0:
        normalized["schema_version"] = 1
        normalized.setdefault("discovered_order", [])
        if isinstance(normalized.get("objects"), dict):
            migrated_objects = {}
            for key, raw in normalized["objects"].items():
                if not isinstance(raw, dict):
                    migrated_objects[key] = raw
                    continue
                item = dict(raw)
                item.setdefault("ddl_raw", "")
                item.setdefault("ddl_error", None)
                item.setdefault("dependencies", [])
                item.setdefault("variant_keys", [])
                item.setdefault("declared_constraints", [])
                item.setdefault("discovered_at", "")
                migrated_objects[key] = item
            normalized["objects"] = migrated_objects
    try:
        artifact = StructuralArtifact.model_validate(normalized)
    except PydanticValidationError as exc:
        raise SnapshotValidationError(f"Invalid structural snapshot artifact: {exc}") from exc
    for key, obj in artifact.objects.items():
        if key != obj.key:
            raise SnapshotValidationError(
                "Structural artifact object key does not match its mapping key"
            )
    return artifact
