from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Set, Tuple

from semantic_context_engine.models import ColumnMeta, ObjectSnapshot, VariantKey

import json
import re


def canonical_ddl(ddl_raw: str, dialect: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """Return comment-free canonical SQL, preserving raw text on parse failure."""
    try:
        import sqlglot
        from sqlglot import exp

        expression = sqlglot.parse_one(
            ddl_raw, read=dialect if dialect and dialect != "generic" else None
        )
        if expression is None or not isinstance(expression, exp.Create):
            raise ValueError("DDL is not a CREATE statement")
        return expression.sql(
            dialect=dialect if dialect and dialect != "generic" else None,
            comments=False,
        ), None
    except Exception:
        normalized = _normalize_whitespace(ddl_raw)
        # Parser exceptions can include literal SQL fragments; keep a stable
        # diagnostic without copying potentially sensitive DDL into reports.
        return (
            normalized,
            "DDL could not be parsed; inferred dependencies are unavailable",
        )


def _normalize_whitespace(ddl: str) -> str:
    """Normaliza whitespace no DDL."""
    # Replace newlines with Spaces, collapse multiple spaces
    result = ddl.replace("\r\n", "\n").replace("\r", "\n")
    # Preserve structure: split by common SQL keywords and re-join
    # A abordagem simples: lowercase normalize e collapse spaces
    result = re.sub(r"\s+", " ", result)
    # Ensure single spaces around key tokens
    result = result.strip()
    return result


def extract_dependencies(
    ddl_canonical: str, ddl_raw: str, dialect: Optional[str] = None
) -> Set[str]:
    """Extract physical table references from SQLGlot scopes.

    CTE/subquery aliases are represented as scopes and excluded. Physical table
    references are deduplicated; the CREATE target is excluded as self-reference.
    On parse failure return no inferred dependencies (the caller retains the
    parser diagnostic and must not treat uncertainty as verified lineage).
    """
    try:
        import sqlglot
        from sqlglot import exp
        from sqlglot.optimizer.scope import traverse_scope

        sql = ddl_canonical or ddl_raw
        statements = sqlglot.parse(sql, read=dialect if dialect and dialect != "generic" else None)
        if len(statements) != 1 or statements[0] is None:
            return set()
        statement = statements[0]
        if not isinstance(statement, exp.Create):
            return set()
        target = statement.this
        target_parts = tuple(
            part.name.casefold() for part in target.parts if isinstance(part, exp.Identifier)
        )
        query = statement.expression
        if query is None:
            return set()
        result: Set[str] = set()
        for scope in traverse_scope(query):
            for source in scope.sources.values():
                if not isinstance(source, exp.Table):
                    continue
                if not all(isinstance(part, exp.Identifier) for part in source.parts):
                    continue
                parts = tuple(part.name for part in source.parts)
                if not parts or tuple(part.casefold() for part in parts) == target_parts:
                    continue
                result.add(".".join(parts).upper())
        return result
    except Exception:
        return set()


def compute_fingerprint(
    fqn: str,
    object_type: str,
    description: Optional[str],
    hint: Optional[str],
    table_comment: Optional[str],
    columns: Mapping[str, object],  # name -> data_type or canonical column fields
    ddl_canonical: str,
    variant_keys: Optional[List[dict]] = None,
    declared_constraints: Optional[List[dict]] = None,
) -> str:
    """Computa o fingerprint de um objeto (spec §5.5).

    Cobre: fqn, object_type, description, hint, table_comment,
    columns, ddl_canonical, variant_keys. Fica fora: ddl_raw, ddl_error,
    dependencies (derivado), discovered_at.
    """
    import hashlib

    # Normalize columns: sort by key, ensure data_type strings
    norm_columns: Dict[str, object] = {}
    for name, value in sorted(columns.items()):
        if isinstance(value, dict):
            norm_columns[name] = {
                "data_type": value.get("data_type", ""),
                "nullable": value.get("nullable", True),
                "comment": value.get("comment"),
            }
        else:
            # Keep the historical helper form for callers supplying only types.
            norm_columns[name] = str(value)

    # Normalize variant_keys
    norm_variant_keys: List[dict] = []
    if variant_keys:
        for vk in sorted(
            variant_keys,
            key=lambda x: (
                x.get("column", ""),
                x.get("discriminator", ""),
                x.get("key", ""),
                x.get("value_type", ""),
            ),
        ):
            norm_variant_keys.append(
                {
                    "column": vk.get("column", ""),
                    "discriminator": vk.get("discriminator", ""),
                    "key": vk.get("key", ""),
                    "value_type": vk.get("value_type", ""),
                    "status": vk.get("status", "complete"),
                }
            )

    fingerprint_data = {
        "fqn": fqn,
        "object_type": object_type,
        "description": description or "",
        "hint": hint or "",
        "table_comment": table_comment or "",
        "columns": norm_columns,
        "ddl_canonical": ddl_canonical,
        "variant_keys": norm_variant_keys,
        "declared_constraints": declared_constraints or [],
    }

    fingerprint_str = json.dumps(fingerprint_data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(fingerprint_str.encode("utf-8")).hexdigest()[:32]


def normalize_object_metadata(metadata: dict, dialect: Optional[str] = None) -> ObjectSnapshot:
    """Normaliza dict RawObjectMetadata em ObjectSnapshot (pure Python)."""
    if not isinstance(metadata, dict):
        raise TypeError("Object metadata must be a mapping")
    # Extract fields
    key = metadata.get("key", "")
    fqn = metadata.get("fqn", "")
    object_type = metadata.get("object_type", "VIEW")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Object metadata requires a non-empty canonical key")
    if not isinstance(fqn, str) or not fqn.strip():
        raise ValueError(f"Object {key!r} requires a non-empty FQN")
    if not isinstance(object_type, str) or not object_type.strip():
        raise ValueError(f"Object {key!r} requires a non-empty object_type")
    description = metadata.get("description")
    hint = metadata.get("hint")
    table_comment = metadata.get("table_comment")

    # Columns
    columns_raw = metadata.get("columns", {})
    if not isinstance(columns_raw, dict) or not columns_raw:
        raise ValueError(f"Object {key!r} requires a non-empty columns mapping")
    columns: Dict[str, ColumnMeta] = {}
    for name, value in columns_raw.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"Object {key!r} has an invalid column name")
        if isinstance(value, dict):
            if set(value) - {"data_type", "nullable", "comment"}:
                raise ValueError(f"Object {key!r} column {name!r} has unknown fields")
            dtype = value.get("data_type")
            nullable = value.get("nullable", True)
            comment = value.get("comment")
            if (
                not isinstance(dtype, str)
                or not dtype.strip()
                or type(nullable) is not bool
                or (comment is not None and not isinstance(comment, str))
            ):
                raise ValueError(f"Object {key!r} column {name!r} has invalid metadata")
            columns[name] = ColumnMeta(
                name=name, data_type=dtype, nullable=nullable, comment=comment
            )
        elif isinstance(value, str) and value.strip():
            columns[name] = ColumnMeta(name=name, data_type=value, nullable=True)
        else:
            raise ValueError(f"Object {key!r} column {name!r} requires a data type")

    # DDL
    ddl_raw = metadata.get("ddl_raw", "")
    ddl_canonical, ddl_error = canonical_ddl(ddl_raw, dialect=dialect)
    # A connector may deliberately omit DDL when permissions prevent reading it.
    # Preserve that source diagnostic instead of replacing it with the generic
    # validation error produced for an empty string.
    source_ddl_error = metadata.get("ddl_error")
    if source_ddl_error:
        ddl_error = str(source_ddl_error)

    # Dependencies
    deps_raw = metadata.get("dependencies")
    if deps_raw is None:
        deps = extract_dependencies(ddl_canonical, ddl_raw, dialect=dialect) if ddl_raw else set()
    elif isinstance(deps_raw, (list, tuple, set, frozenset)):
        deps = set(deps_raw)
    else:
        raise ValueError(f"Object {key!r} dependencies must be a sequence")

    # Filter out the view's own name from dependencies
    # Extract the base name from fqn
    fqn_parts = fqn.split(".")
    base_name = fqn_parts[-1] if fqn_parts else ""

    # Remove the view's own name from deps if present
    deps.discard(base_name)

    # Compute fingerprint (excluindo ddl_raw, ddl_error, dependencies, discovered_at)
    # variant_discriminators may be None or dict
    vd = metadata.get("variant_discriminators") or {}
    if not isinstance(vd, dict):
        raise ValueError(f"Object {key!r} variant_discriminators must be a mapping")
    variant_keys_list: List[dict] = []
    for col_name, discriminator_expr in vd.items():
        if not isinstance(col_name, str) or col_name not in columns:
            raise ValueError(f"Object {key!r} has a discriminator for an unknown column")
        if not isinstance(discriminator_expr, str) or not discriminator_expr.strip():
            raise ValueError(f"Object {key!r} has an invalid discriminator expression")
        # Parse discriminator like "PAYLOAD:type::string"
        parts = discriminator_expr.split(":")
        if len(parts) >= 2:
            col = parts[0].strip()
            type_part = ":".join(parts[1:])
            if "::" in type_part:
                _, value_type = type_part.split("::", 1)
            else:
                value_type = type_part
            variant_keys_list.append(
                {
                    "column": col,
                    "discriminator": discriminator_expr,
                    "key": col,
                    "value_type": value_type,
                }
            )

    # D19: declared constraints are evidence only; never trust them as an
    # approval. Normalize a small explicit contract so malformed connector
    # metadata cannot silently create arbitrary joins.
    raw_constraints = metadata.get("declared_constraints", [])
    if not isinstance(raw_constraints, list):
        raise ValueError(f"Object {key!r} declared_constraints must be a list")
    constraints = []
    for item in raw_constraints:
        if not isinstance(item, dict) or set(item) - {
            "type",
            "columns",
            "target",
            "target_columns",
        }:
            raise ValueError(f"Object {key!r} has an invalid declared constraint")
        ctype = item.get("type")
        cols = item.get("columns")
        if not isinstance(ctype, str) or ctype not in {"primary_key", "foreign_key"}:
            raise ValueError(f"Object {key!r} has an unsupported declared constraint type")
        if (
            not isinstance(cols, list)
            or not cols
            or any(not isinstance(col, str) for col in cols)
            or len(set(cols)) != len(cols)
            or any(col not in columns for col in cols)
        ):
            raise ValueError(f"Object {key!r} declared constraint has invalid columns")
        normalized = {"type": ctype, "columns": list(cols)}
        if ctype == "foreign_key":
            target = item.get("target")
            target_cols = item.get("target_columns")
            if (
                not isinstance(target, str)
                or not target.strip()
                or not isinstance(target_cols, list)
                or not target_cols
                or len(target_cols) != len(cols)
                or any(not isinstance(col, str) or not col.strip() for col in target_cols)
                or len(set(target_cols)) != len(target_cols)
            ):
                raise ValueError(f"Object {key!r} has an invalid declared foreign key")
            normalized.update({"target": target, "target_columns": list(target_cols)})
        elif "target" in item or "target_columns" in item:
            raise ValueError(f"Object {key!r} primary key cannot have a target")
        constraints.append(normalized)
    constraints.sort(key=lambda x: json.dumps(x, sort_keys=True, separators=(",", ":")))

    # Columns as dict of str for fingerprint (data_type strings)
    columns_for_fp = {
        name: {
            "data_type": col.data_type,
            "nullable": col.nullable,
            "comment": col.comment,
        }
        for name, col in columns.items()
    }

    fingerprint = compute_fingerprint(
        fqn=fqn,
        object_type=object_type,
        description=description,
        hint=hint,
        table_comment=table_comment,
        columns=columns_for_fp,
        ddl_canonical=ddl_canonical,
        variant_keys=variant_keys_list,
        declared_constraints=constraints,
    )

    return ObjectSnapshot(
        key=key,
        fqn=fqn,
        object_type=object_type,
        description=description,
        hint=hint,
        table_comment=table_comment,
        columns=columns,
        ddl_canonical=ddl_canonical,
        ddl_raw=ddl_raw,
        ddl_error=ddl_error,
        dependencies=deps,
        variant_keys=[VariantKey(**item) for item in variant_keys_list],
        declared_constraints=constraints,
        fingerprint=fingerprint,
        discovered_at=metadata.get("discovered_at", ""),
    )
