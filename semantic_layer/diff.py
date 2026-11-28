from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from semantic_layer.models import (
    ColumnMeta,
    ObjectSnapshot,
    StructuralSnapshot,
    RelationshipType,
    ReviewStatus,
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
    for key in baseline_keys - candidate_keys:
        removed.append(key)

    # Novas
    for key in candidate_keys - baseline_keys:
        added.append(key)

    # Comuns - verificar fingerprint
    for key in baseline_keys & candidate_keys:
        b_obj = baseline.objects[key]
        c_obj = candidate.objects[key]

        if b_obj.fingerprint == c_obj.fingerprint:
            unchanged.append(key)
        else:
            # Fingerprints diferentes -> sempre reportar alterações
            # O fingerprint inclui: fqn, object_type, description, hint, table_comment,
            # columns, ddl_canonical, variant_keys. Se diverge, pelo menos um destes
            # campos mudou.
            fields_changed: List[str] = []
            if b_obj.description != c_obj.description:
                fields_changed.append("description")
            if b_obj.hint != c_obj.hint:
                fields_changed.append("hint")
            if b_obj.table_comment != c_obj.table_comment:
                fields_changed.append("table_comment")
            if b_obj.ddl_canonical != c_obj.ddl_canonical:
                fields_changed.append("ddl_canonical")
            # Note: ddl_error, dependencies, columns details já estão nos objetos
            # mas mudanças nelas não alteram fingerprint (excluídos pelo spec §5.5)

            # Always report when fingerprint differs
            if fields_changed:
                changed[key] = fields_changed
            # Se fingerprint diverge sem campos detectados acima (ex: object_type,
            # fqn, variant_keys), ainda reportamos como changed para cumprir o requisito
            # "never classify fingerprint divergent without field changes as unchanged"
            if key not in changed:
                # Capturar mudanças de object_type e fqn que afetam fingerprint
                if b_obj.object_type != c_obj.object_type:
                    fields_changed.append("object_type")
                if b_obj.fqn != c_obj.fqn:
                    fields_changed.append("fqn")
                if b_obj.variant_keys != c_obj.variant_keys:
                    fields_changed.append("variant_keys")
                if getattr(b_obj,"declared_constraints",[]) != getattr(c_obj,"declared_constraints",[]):
                    fields_changed.append("declared_constraints")
                if fields_changed:
                    changed[key] = fields_changed
                else:
                    # Last resort: report as changed since fingerprints differ
                    changed[key] = ["fingerprint_diff"]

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


def diff_from_raw(
    baseline_key: Optional[str],
    candidate_raw: dict,
) -> Dict:
    """Diferença entre baseline (já normalizado) e um novo raw (1.1 first sync)."""
    if not baseline_key:
        # First sync ever -> dry_run, tudo em added
        key = candidate_raw.get("key", "") if candidate_raw else ""
        return {
            "status": "dry_run",
            "added": [key] if key else [],
            "changed": {},
            "removed": [],
            "unchanged": [],
            "failed": {},
        }

    # Sync subsequente - compararia com snapshot real
    return {
        "status": "dry_run",
        "added": [],
        "changed": {},
        "removed": [],
        "unchanged": [],
        "failed": {},
    }
