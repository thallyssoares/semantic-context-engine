from __future__ import annotations

from typing import Dict, List

from semantic_context_engine.models import (
    StructuralSnapshot,
)


def diff_structural(
    baseline: StructuralSnapshot,
    candidate: StructuralSnapshot,
) -> Dict:
    """Diferença estrutural entre dois snapshots (Incremento 1).

    Retorna dicionário com:
    - added: chaves novas no candidate
    - changed: chaves com alterações (listas de campos)
    - unchanged: chaves idênticas (fingerprint igual)
    - removed: chaves removidas
    - failed: chaves com erro de DDL
    - status: "dry_run" | "published" | "no_changes" | "failed"
    """
    added: List[str] = []
    changed: Dict[str, List[str]] = {}
    unchanged: List[str] = []
    removed: List[str] = []
    failed: Dict[str, str] = {}

    baseline_keys = set(baseline.objects.keys())
    candidate_keys = set(candidate.objects.keys())

    # Removidas
    for key in sorted(baseline_keys - candidate_keys):
        removed.append(key)

    # Novas
    for key in sorted(candidate_keys - baseline_keys):
        added.append(key)

    # Comuns - verificar fingerprint
    for key in sorted(baseline_keys & candidate_keys):
        b_obj = baseline.objects[key]
        c_obj = candidate.objects[key]

        if b_obj.fingerprint == c_obj.fingerprint:
            unchanged.append(key)
        else:
            # Report exact canonical field groups in stable order. Fingerprints
            # remain the authority for whether an object changed; the field list
            # explains all modeled fingerprint inputs without inventing a diff.
            fields_changed: List[str] = []
            if b_obj.fqn != c_obj.fqn:
                fields_changed.append("fqn")
            if b_obj.object_type != c_obj.object_type:
                fields_changed.append("object_type")
            if b_obj.description != c_obj.description:
                fields_changed.append("description")
            if b_obj.hint != c_obj.hint:
                fields_changed.append("hint")
            if b_obj.table_comment != c_obj.table_comment:
                fields_changed.append("table_comment")
            if b_obj.columns != c_obj.columns:
                fields_changed.append("columns")
            if b_obj.ddl_canonical != c_obj.ddl_canonical:
                fields_changed.append("ddl_canonical")
            if b_obj.variant_keys != c_obj.variant_keys:
                fields_changed.append("variant_keys")
            if getattr(b_obj, "declared_constraints", []) != getattr(
                c_obj, "declared_constraints", []
            ):
                fields_changed.append("declared_constraints")
            changed[key] = fields_changed or ["fingerprint_diff"]

    # DDL is best-effort (D15); availability/parse errors are reported by sync
    # as ddl_unavailable and do not invalidate otherwise sound metadata.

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
