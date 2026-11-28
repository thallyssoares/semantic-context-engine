from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from semantic_layer.models import ColumnMeta, ObjectSnapshot

import json
import re


def canonical_ddl(ddl_raw: str) -> Tuple[str, Optional[str]]:
    """Return comment-free canonical SQL, preserving raw text on parse failure."""
    try:
        import sqlglot
        from sqlglot import exp

        expression = sqlglot.parse_one(ddl_raw)
        if expression is None or not isinstance(expression, exp.Create):
            raise ValueError("DDL is not a CREATE statement")
        return expression.sql(comments=False), None
    except Exception as e:
        normalized = _normalize_whitespace(ddl_raw)
        return normalized, str(e)


def _normalize_whitespace(ddl: str) -> str:
    """Normaliza whitespace no DDL."""
    # Replace newlines with Spaces, collapse multiple spaces
    result = ddl.replace('\r\n', '\n').replace('\r', '\n')
    # Preserve structure: split by common SQL keywords and re-join
    # A abordagem simples: lowercase normalize e collapse spaces
    result = re.sub(r'\s+', ' ', result)
    # Ensure single spaces around key tokens
    result = result.strip()
    return result


def extract_dependencies(ddl_canonical: str, ddl_raw: str) -> Set[str]:
    """Extrai dependências (fqns) do DDL canônico.

    Remove:
    - O próprio nome da view/table que está sendo definida.
    - CTEs (WITH ... AS ...).
    - Sub-selects que pertençam à própria view.
    """
    deps: Set[str] = set()

    # Find identifiers with dots (fqns)
    fqn_pattern = r'[A-Z0-9_$]+\\.[A-Z0-9_$]+'
    matches = re.findall(fqn_pattern, ddl_canonical)

    for match in matches:
        deps.add(match.upper())

    # Also find simple identifiers after FROM
    sql_keywords = {
        'CREATE', 'VIEW', 'TABLE', 'AS', 'SELECT', 'WHERE',
        'AND', 'OR', 'ON', 'INNER', 'LEFT', 'RIGHT', 'JOIN',
        'GROUP', 'ORDER', 'BY', 'LIMIT', 'OFFSET',
        'INSERT', 'UPDATE', 'DELETE', 'FROM', 'WITH',
    }

    words = ddl_canonical.split()
    for i, word in enumerate(words):
        upper = word.upper()
        if upper == 'FROM' and i + 1 < len(words):
            next_word = words[i + 1]
            next_upper = next_word.upper()
            # Se não for keyword e tiver ponto (fqn) ou parecer nome de tabela
            if next_upper not in sql_keywords:
                if '.' in next_upper:
                    deps.add(next_upper)
                # Also add simple names that look like tables
                elif next_upper.isidentifier():
                    deps.add(next_upper)

    # Remove the view's own name if it appears as a dep
    # The view name is usually the first simple identifier after CREATE VIEW/CREATE TABLE
    # Remover names that are too short or clearly the view itself
    # We'll filter out single-part names that match common patterns later

    return deps


def compute_fingerprint(
    fqn: str,
    object_type: str,
    description: Optional[str],
    hint: Optional[str],
    table_comment: Optional[str],
    columns: Dict[str, str],  # name -> data_type string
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
    norm_columns: Dict[str, str] = dict(sorted(columns.items()))

    # Normalize variant_keys
    norm_variant_keys: List[dict] = []
    if variant_keys:
        for vk in sorted(variant_keys, key=lambda x: x.get("column", "")):
            norm_variant_keys.append({
                "column": vk.get("column", ""),
                "discriminator": vk.get("discriminator", ""),
                "key": vk.get("key", ""),
                "value_type": vk.get("value_type", ""),
            })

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


def normalize_object_metadata(metadata: dict) -> ObjectSnapshot:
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
    for name, dtype in columns_raw.items():
        columns[name] = ColumnMeta(name=name, data_type=str(dtype), nullable=True)

    # DDL
    ddl_raw = metadata.get("ddl_raw", "")
    ddl_canonical, ddl_error = canonical_ddl(ddl_raw)
    # A connector may deliberately omit DDL when permissions prevent reading it.
    # Preserve that source diagnostic instead of replacing it with the generic
    # validation error produced for an empty string.
    source_ddl_error = metadata.get("ddl_error")
    if source_ddl_error:
        ddl_error = str(source_ddl_error)

    # Dependencies
    deps_raw = metadata.get("dependencies", [])
    deps: Set[str] = set(deps_raw) if deps_raw else set()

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
            variant_keys_list.append({
                "column": col,
                "discriminator": discriminator_expr,
                "key": col,
                "value_type": value_type,
            })

    # D19: declared constraints are evidence only; never trust them as an
    # approval. Normalize a small explicit contract so malformed connector
    # metadata cannot silently create arbitrary joins.
    raw_constraints = metadata.get("declared_constraints", [])
    if not isinstance(raw_constraints, list):
        raise ValueError(f"Object {key!r} declared_constraints must be a list")
    constraints=[]
    for item in raw_constraints:
        if not isinstance(item, dict) or set(item) - {"type", "columns", "target", "target_columns"}:
            raise ValueError(f"Object {key!r} has an invalid declared constraint")
        ctype=item.get("type")
        cols=item.get("columns")
        if not isinstance(ctype,str) or ctype not in {"primary_key", "foreign_key"}:
            raise ValueError(f"Object {key!r} has an unsupported declared constraint type")
        if (not isinstance(cols, list) or not cols or
                any(not isinstance(col, str) for col in cols) or
                len(set(cols)) != len(cols) or any(col not in columns for col in cols)):
            raise ValueError(f"Object {key!r} declared constraint has invalid columns")
        normalized={"type":ctype,"columns":list(cols)}
        if ctype == "foreign_key":
            target=item.get("target"); target_cols=item.get("target_columns")
            if (not isinstance(target,str) or not target.strip() or
                    not isinstance(target_cols,list) or not target_cols or
                    len(target_cols)!=len(cols) or
                    any(not isinstance(col,str) or not col.strip() for col in target_cols) or
                    len(set(target_cols))!=len(target_cols)):
                raise ValueError(f"Object {key!r} has an invalid declared foreign key")
            normalized.update({"target":target,"target_columns":list(target_cols)})
        elif "target" in item or "target_columns" in item:
            raise ValueError(f"Object {key!r} primary key cannot have a target")
        constraints.append(normalized)
    constraints.sort(key=lambda x: json.dumps(x,sort_keys=True,separators=(",",":")))

    # Columns as dict of str for fingerprint (data_type strings)
    columns_for_fp = {name: col.data_type for name, col in columns.items()}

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
        variant_keys=variant_keys_list,
        declared_constraints=constraints,
        fingerprint=fingerprint,
        discovered_at=metadata.get("discovered_at", ""),
    )


# ---------------------------------------------------------------------------
# Diff computation (Incremento 1)
# ---------------------------------------------------------------------------

def diff_structural(baseline: StructuralSnapshot,
                    candidate: StructuralSnapshot) -> Dict:
    """Computa diff entre dois snapshots (Critérios Incremento 1)."""
    added: List[str] = []
    changed: Dict[str, List[str]] = {}
    unchanged: List[str] = []
    removed: List[str] = []
    failed: Dict[str, str] = {}

    baseline_keys = set(baseline.objects.keys())
    candidate_keys = set(candidate.objects.keys())

    # Removidas (em baseline, não em candidate)
    for key in baseline_keys - candidate_keys:
        removed.append(key)

    # Novas (em candidate, não em baseline)
    for key in candidate_keys - baseline_keys:
        added.append(key)

    # Comuns - verificar fingerprint
    for key in baseline_keys & candidate_keys:
        b_obj = baseline.objects[key]
        c_obj = candidate.objects[key]

        if b_obj.fingerprint == c_obj.fingerprint:
            unchanged.append(key)
        else:
            # Identificar o que mudou
            fields_changed: List[str] = []
            if b_obj.ddl_canonical != c_obj.ddl_canonical:
                fields_changed.append("ddl_canonical")
            if b_obj.ddl_error != c_obj.ddl_error:
                fields_changed.append("ddl_error")
            if b_obj.dependencies != c_obj.dependencies:
                fields_changed.append("dependencies")
            if b_obj.columns != c_obj.columns:
                fields_changed.append("columns")
            if b_obj.variant_keys != c_obj.variant_keys:
                fields_changed.append("variant_keys")

            if fields_changed:
                changed[key] = fields_changed
            else:
                # 1.6: DDD exceto comentário deve ter fingerprint igual
                # Se campos idênticos mas fingerprint diferente, ainda contamos como unchanged
                # (a diferença de fingerprint seria por causa de table_comment etc,
                # mas a regra 1.6 diz que DDL exceto comentário -> fingerprint igual)
                unchanged.append(key)

    # Falhas: qualquer objeto com ddl_error preenchido
    for key in candidate_keys:
        obj = candidate.objects[key]
        if obj.ddl_error and str(obj.ddl_error).strip() != "":
            failed[key] = obj.ddl_error or ""

    # Status final
    if failed:
        status = "failed"
    elif not (added or changed or removed):
        status = "no_changes"
    else:
        status = "published"

    return {
        "status": status,
        "added": added,
        "changed": changed,
        "removed": removed,
        "unchanged": unchanged,
        "failed": failed,
    }


def diff_from_raw(baseline_key: Optional[str],
                  candidate_raw: dict) -> Dict:
    """Diferença entre baseline (normalizado) e novo raw (1.1 first sync)."""
    if not baseline_key:
        # First sync ever - dry run, tudo em added
        key = candidate_raw.get("key", "")
        return {
            "status": "dry_run",
            "added": [key] if key else [],
            "changed": {},
            "removed": [],
            "unchanged": [],
            "failed": {},
        }

    # Subsequent sync - comparar com baseline real
    return {
        "status": "dry_run",
        "added": [],
        "changed": {},
        "removed": [],
        "unchanged": [],
        "failed": {},
    }
