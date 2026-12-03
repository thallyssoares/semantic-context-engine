"""Read-only runtime catalog view over a published namespace."""

from __future__ import annotations

import time
import json
import re
import threading
from collections import defaultdict
from functools import wraps
from typing import Any

from semantic_context_engine.registry import Registry
from semantic_context_engine.errors import safe_error_label
from semantic_context_engine.models import StructuralSnapshot
from semantic_context_engine.relations import (
    measure_guidance_signature,
    suppress_unverified_preaggregation_advice,
)


def _llm_annotations_status(rel: dict) -> str:
    """Expose relation prose as explicitly non-authoritative metadata.

    Legacy catalogs may have concatenated model-authored caution with
    deterministic warnings and lack an origin marker. Keep that prose intact,
    but do not claim it is absent or classify it as model-authored with
    certainty.
    """
    marker = rel.get("llm_annotations_status")
    if marker == "unverified" or rel.get("answers"):
        return "unverified"
    if marker == "not_provided":
        return "not_provided"
    caution = rel.get("caution")
    if isinstance(caution, str) and caution.strip() and rel.get("origin") != "override":
        return "indeterminate"
    return "not_provided"


def _verified_hierarchy_details(paths, evidence, valid_columns: set[str]) -> list[dict[str, Any]]:
    """Keep runtime paths only when every edge has non-vacuous verified evidence."""
    if not isinstance(paths, list) or not isinstance(evidence, list):
        return []
    details = []
    for path in paths:
        if (
            not isinstance(path, list)
            or len(path) < 2
            or any(not isinstance(node, str) or node not in valid_columns for node in path)
            or len(set(path)) != len(path)
        ):
            continue
        edges: list[dict[str, Any]] = []
        for parent, child in zip(path, path[1:]):
            matches = [
                row
                for row in evidence
                if isinstance(row, dict)
                and row.get("parent") == parent
                and row.get("child") == child
            ]
            if not matches or any(
                row.get("status") != "verified"
                or not isinstance(row.get("rows"), int)
                or row.get("rows", 0) <= 0
                or not isinstance(row.get("child_groups"), int)
                or row.get("child_groups", 0) <= 1
                or not isinstance(row.get("parent_values"), int)
                or row.get("parent_values", 0) <= 1
                or row.get("violating_child_groups", 0) != 0
                for row in matches
            ):
                edges = []
                break
            edges.extend(dict(row) for row in matches)
        if edges:
            details.append({"path": list(path), "status": "verified", "edges": edges})
    return details


def _coverage_slices_complete(slices: Any, expected_count: Any) -> bool:
    """Treat ambiguous or duplicate slice identities as incomplete evidence."""
    if type(expected_count) is not int or expected_count <= 0:
        return False
    if not isinstance(slices, list) or len(slices) != expected_count:
        return False
    identities: list[str] = []
    for row in slices:
        if not isinstance(row, dict) or not isinstance(row.get("slice"), str):
            return False
        rows = row.get("rows")
        non_null = row.get("non_null")
        if type(rows) is not int or type(non_null) is not int or rows <= 0 or rows != non_null:
            return False
        identities.append(row["slice"])
    return len(identities) == len(set(identities))


def _approved_discriminator_domains(fields: dict[str, Any]) -> dict[str, set[str]] | None:
    """Read all approved discriminator domains from existing policy evidence.

    Return None when persisted evidence is malformed or contradictory. These
    allowlists already exist in discriminator grain evidence; formula coverage
    must not persist another copy.
    """
    source_rows = fields.get("discriminator_grain_evidence", [])
    if not isinstance(source_rows, list):
        return None
    domains: dict[str, set[str]] = {}
    for row in source_rows:
        if not isinstance(row, dict):
            return None
        discriminator = row.get("discriminator")
        values = row.get("approved_values")
        if (
            not isinstance(discriminator, str)
            or not discriminator
            or not isinstance(values, list)
            or not values
            or any(not isinstance(value, str) for value in values)
            or len(values) != len(set(values))
        ):
            return None
        domain = set(values)
        if discriminator in domains and domains[discriminator] != domain:
            return None
        domains[discriminator] = domain
    return domains


def _approved_slice_identities(fields: dict[str, Any], discriminator: str) -> set[str] | None:
    """Return one approved domain, or None if persisted evidence is ambiguous."""
    domains = _approved_discriminator_domains(fields)
    return domains.get(discriminator) if domains is not None else None


def _safe_formula_coverage(fields: dict[str, Any], valid_columns: set[str]) -> list[dict[str, Any]]:
    """Project persisted coverage without exposing unapproved slice values."""
    source_rows = fields.get("formula_coverage", [])
    if not isinstance(source_rows, list):
        return []
    safe_rows = []
    for row in source_rows:
        if not isinstance(row, dict):
            continue
        column = row.get("column")
        discriminator = row.get("discriminator")
        if (
            not isinstance(column, str)
            or column not in valid_columns
            or not isinstance(discriminator, str)
            or discriminator not in valid_columns
        ):
            continue
        approved = _approved_slice_identities(fields, discriminator)
        slices = row.get("slices")
        safe_slices = []
        invalid_identity = approved is None or not isinstance(slices, list)
        seen: set[str] = set()
        if isinstance(slices, list):
            for item in slices:
                if not isinstance(item, dict):
                    invalid_identity = True
                    continue
                identity = item.get("slice")
                if (
                    not isinstance(identity, str)
                    or approved is None
                    or identity not in approved
                    or identity in seen
                ):
                    invalid_identity = True
                    continue
                seen.add(identity)
                safe_item: dict[str, Any] = {"slice": identity}
                for count_key in ("rows", "non_null"):
                    count = item.get(count_key)
                    if type(count) is int and count >= 0:
                        safe_item[count_key] = count
                    else:
                        invalid_identity = True
                safe_slices.append(safe_item)
        expected_count = row.get("expected_slice_count")
        status = row.get("status")
        if status == "measured" and approved is not None and seen != approved:
            invalid_identity = True
        safe_row: dict[str, Any] = {
            "column": column,
            "discriminator": discriminator,
            "status": (
                status
                if isinstance(status, str)
                and status in {"measured", "unverified", "unsupported"}
                and not invalid_identity
                else "unverified"
            ),
            "slices": safe_slices,
        }
        if type(expected_count) is int and expected_count >= 0:
            safe_row["expected_slice_count"] = expected_count
        safe_rows.append(safe_row)
    grouped_indices: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, row in enumerate(safe_rows):
        grouped_indices[(row["column"], row["discriminator"])].append(index)
    duplicate_indices: set[int] = set()
    for indices in grouped_indices.values():
        if len(indices) < 2:
            continue
        signatures = [
            (
                safe_rows[index]["status"],
                safe_rows[index].get("expected_slice_count"),
                safe_rows[index]["slices"],
            )
            for index in indices
        ]
        if any(signature != signatures[0] for signature in signatures[1:]):
            for index in indices:
                safe_rows[index]["status"] = "unverified"
                safe_rows[index]["slices"] = []
        else:
            duplicate_indices.update(indices[1:])
    return [row for index, row in enumerate(safe_rows) if index not in duplicate_indices]


def _synchronized(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class RuntimeView:
    """Cached, read-only catalog view. It never creates directories or writes."""

    def __init__(
        self,
        storage,
        namespace: str,
        ttl_seconds: int = 600,
        *,
        scope=None,
        payload_budget_bytes: int = 65536,
    ):
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds < 0:
            raise ValueError("ttl_seconds must be a non-negative integer")
        if scope is not None and (
            not isinstance(scope, (list, tuple, set, frozenset))
            or any(not isinstance(key, str) for key in scope)
        ):
            raise ValueError("scope must be a collection of catalog keys")
        if (
            isinstance(payload_budget_bytes, bool)
            or not isinstance(payload_budget_bytes, int)
            or payload_budget_bytes < 256
        ):
            raise ValueError("payload_budget_bytes must be an integer of at least 256")
        self._scope: frozenset[str] | None = None if scope is None else frozenset(scope)
        self._payload_budget_bytes = payload_budget_bytes
        self._lock = threading.RLock()
        self._registry = Registry(storage, namespace)
        self._ttl = ttl_seconds
        self._loaded_at = 0.0
        self._snapshot: StructuralSnapshot | None = None
        self._semantic: dict[str, Any] = {}
        self._overrides: dict[str, Any] = {"schema_version": 1, "relationships": []}
        self._stale = False
        self._catalog_version: str | None = None
        self._override_revision: str | None = None

    @classmethod
    def from_storage(cls, storage, namespace: str, ttl_seconds: int = 600, **kwargs):
        return cls(storage, namespace, ttl_seconds, **kwargs)

    @_synchronized
    def _refresh(self):
        now = time.monotonic()
        try:
            # Revisions are checked on every call, even inside the TTL, so a
            # human override cannot remain hidden behind a warm cache.
            pointer = self._registry.read_active_pointer()
            if pointer is None:
                raise FileNotFoundError("No active catalog snapshot")
            version = pointer["version"]
            override_revision = self._registry.override_revision()
            same_bundle = (
                self._snapshot is not None
                and self._catalog_version == version
                and self._override_revision == override_revision
            )
            if same_bundle and now - self._loaded_at < self._ttl:
                self._stale = False
                return True, None
            snapshot = self._registry.load_active(pointer=pointer)
            if snapshot is None:
                raise FileNotFoundError("No active catalog snapshot")
            semantic = self._registry.load_semantic(snapshot.version)
            overrides = self._registry.load_overrides()
            # Do not cache a mixed generation if publication or human edits
            # raced the reads. Retry on the next call instead.
            if (self._registry.read_active_pointer() or {}).get(
                "version"
            ) != version or self._registry.override_revision() != override_revision:
                raise RuntimeError("Catalog changed during refresh")
            self._snapshot, self._semantic, self._overrides = (
                snapshot,
                semantic,
                overrides,
            )
            self._catalog_version, self._override_revision = version, override_revision
            self._loaded_at = now
            self._stale = False
            return True, None
        except Exception:
            if self._snapshot is not None:
                self._stale = True
                return True, "catalog_storage_unavailable; serving cached snapshot"
            return False, "catalog_unavailable (storage_unavailable)"

    @_synchronized
    def index(self):
        ok, reason = self._refresh()
        if not ok:
            return {"disponivel": False, "motivo": reason}
        snapshot = self._snapshot
        assert snapshot is not None
        object_overrides = self._object_overrides()
        return [
            {
                "chave": key,
                "tabela": obj.fqn,
                "descricao": object_overrides.get(key, {}).get("description")
                or self._entity(key).get("description")
                or obj.description
                or obj.hint
                or "",
            }
            for key, obj in snapshot.objects.items()
            if self._scope is None or key in self._scope
        ]

    @_synchronized
    def detail(self, objects, columns=None):
        ok, reason = self._refresh()
        if not ok:
            return {"disponivel": False, "motivo": reason}
        snapshot = self._snapshot
        assert snapshot is not None
        if not isinstance(objects, (list, tuple)) or not 1 <= len(objects) <= 3:
            return {"disponivel": False, "motivo": "Informe de 1 a 3 objetos."}
        if any(not isinstance(key, str) for key in objects):
            return {
                "disponivel": False,
                "motivo": "As chaves de objeto devem ser texto.",
            }
        if len(set(objects)) != len(objects):
            return {
                "disponivel": False,
                "motivo": "Objetos duplicados não são aceitos.",
            }
        if self._scope is not None and not set(objects) <= self._scope:
            return {"disponivel": False, "motivo": "Objeto fora do escopo configurado."}
        missing = [key for key in objects if key not in snapshot.objects]
        if missing:
            return {
                "disponivel": False,
                "motivo": "Objeto ausente no catálogo: " + ", ".join(missing),
            }
        if columns is not None and (
            not isinstance(columns, (list, tuple)) or any(not isinstance(c, str) for c in columns)
        ):
            return {
                "disponivel": False,
                "motivo": "colunas deve ser uma lista de nomes.",
            }

        conflicts = []
        details = []
        for key in objects:
            obj = snapshot.objects[key]
            entity = self._entity(key)
            override = self._object_overrides().get(key, {})
            fields = dict(entity)
            # Human edits replace inferred values only after their references
            # are checked against the active structural snapshot.
            for field in ("description", "grain", "time_column", "limitations"):
                if field not in override:
                    continue
                refs = (
                    override[field]
                    if field == "grain"
                    else ([override[field]] if field == "time_column" else [])
                )
                bad = [ref for ref in refs if ref not in obj.columns]
                if bad:
                    conflicts.append(
                        {
                            "override_id": key,
                            "field": field,
                            "reason": "column_reference_missing",
                        }
                    )
                else:
                    fields[field] = override[field]
            semantic_columns = {
                item.get("name"): dict(item)
                for item in entity.get("columns", [])
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
            for unknown_column in set(override.get("columns", {})) - set(obj.columns):
                conflicts.append(
                    {
                        "override_id": key,
                        "column": unknown_column,
                        "field": "column_override",
                        "reason": "column_reference_missing",
                    }
                )
            requested = set(columns or [])
            families = {
                family: list(names)
                for family, names in fields.get("families", {}).items()
                if isinstance(family, str) and isinstance(names, list)
            }
            out = {
                "chave": key,
                "tabela": obj.fqn,
                "grao": fields.get("grain", []),
                "coluna_tempo": fields.get("time_column"),
                "limitacoes": fields.get("limitations", []),
                "colunas_por_familia": families,
            }
            columns_out = []
            for name, meta in obj.columns.items():
                sm = semantic_columns.get(name, {})
                co = override.get("columns", {}).get(name, {})
                old_family = sm.get("family")
                new_family = co.get("family", old_family)
                if old_family and old_family != new_family and old_family in families:
                    families[old_family] = [col for col in families[old_family] if col != name]
                if new_family:
                    families.setdefault(new_family, [])
                    if name not in families[new_family]:
                        families[new_family].append(name)
                merged = {
                    "coluna": name,
                    "tipo": meta.data_type,
                    "papel": co.get("role", sm.get("role")),
                    "familia": co.get("family", sm.get("family")),
                }
                merged["formula_proposals"] = sm.get("formula_proposals", [])
                # Old persisted model output may contain operand lists without
                # explicit proposal metadata. Expose that only as an unknown,
                # unapproved proposal; never promote it to human approval.
                legacy_refs = sm.get("recompute_from", [])
                if (
                    not merged["formula_proposals"]
                    and isinstance(legacy_refs, list)
                    and legacy_refs
                ):
                    merged["formula_proposals"] = [
                        {
                            "operator": "unknown",
                            "operands": list(legacy_refs),
                            "proposal_status": "proposed",
                            "schema_status": "not_checked",
                            "coverage_status": "not_checked",
                            "numerical_evidence_status": "not_measured",
                            "approval_status": "not_approved",
                        }
                    ]
                raw_formula = co.get("formula")
                formula = raw_formula if isinstance(raw_formula, dict) else {}
                has_human_formula = bool(formula) or bool(co.get("recompute_from"))
                reference_definitions: list[Any] = []
                for owner, field_name in (
                    (formula, "operands"),
                    (formula, "recompute_from"),
                    (co, "recompute_from"),
                ):
                    if field_name in owner and owner[field_name] is not None:
                        reference_definitions.append(owner[field_name])
                refs = reference_definitions[0] if reference_definitions else []
                references_consistent = all(
                    candidate == refs for candidate in reference_definitions[1:]
                )
                expression = formula.get("expression")
                aggregation = formula.get("aggregation")
                explicit_operator = formula.get("operator", "unknown")
                if has_human_formula:
                    valid_refs = (
                        references_consistent
                        and isinstance(refs, list)
                        and bool(refs)
                        and all(isinstance(ref, str) for ref in refs)
                        and len(refs) == len(set(refs))
                        and all(
                            isinstance(ref, str)
                            and ref in obj.columns
                            and ref != name
                            and any(
                                kind in obj.columns[ref].data_type.upper()
                                for kind in (
                                    "INT",
                                    "DECIMAL",
                                    "NUMERIC",
                                    "NUMBER",
                                    "FLOAT",
                                    "DOUBLE",
                                    "REAL",
                                )
                            )
                            and override.get("columns", {})
                            .get(ref, {})
                            .get("role", semantic_columns.get(ref, {}).get("role"))
                            == "additive_measure"
                            for ref in refs
                        )
                    )
                    operator_is_supported = isinstance(
                        explicit_operator, str
                    ) and explicit_operator in {
                        "sum",
                        "ratio_of_sums",
                        "unknown",
                    }
                    aggregation_is_supported = (
                        aggregation
                        in {
                            None,
                            "additive",
                            "ratio_of_sums",
                            "non_additive",
                        }
                        if aggregation is None or isinstance(aggregation, str)
                        else False
                    )
                    effective_operator = (
                        explicit_operator if isinstance(explicit_operator, str) else "invalid"
                    )
                    if effective_operator == "unknown":
                        if aggregation == "additive":
                            effective_operator = "sum"
                        elif aggregation == "ratio_of_sums":
                            effective_operator = "ratio_of_sums"
                    operator_aggregation = {
                        "sum": "additive",
                        "ratio_of_sums": "ratio_of_sums",
                    }.get(effective_operator)
                    operator_consistent = (
                        operator_is_supported
                        and aggregation_is_supported
                        and (
                            operator_aggregation is None
                            or aggregation is None
                            or aggregation == operator_aggregation
                        )
                    )
                    reference_count = len(refs) if isinstance(refs, list) else -1
                    operator_arity_valid = (
                        effective_operator == "unknown"
                        or (effective_operator == "sum" and reference_count == 1)
                        or (effective_operator == "ratio_of_sums" and reference_count == 2)
                    )
                    effective_aggregation = aggregation or operator_aggregation
                    valid_aggregation = False
                    match = None
                    if (
                        effective_operator == "ratio_of_sums"
                        and operator_consistent
                        and operator_arity_valid
                    ):
                        match = re.fullmatch(
                            r"\s*SUM\s*\(\s*([A-Za-z_][\w$]*)\s*\)\s*/\s*SUM\s*\(\s*([A-Za-z_][\w$]*)\s*\)\s*",
                            expression or "",
                            re.I,
                        )
                        valid_aggregation = (
                            effective_aggregation == "ratio_of_sums"
                            and len(refs) == 2
                            and match is not None
                            and list(match.groups()) == refs
                        )
                    elif (
                        effective_operator == "sum" and operator_consistent and operator_arity_valid
                    ):
                        match = (
                            re.fullmatch(
                                r"\s*SUM\s*\(\s*([A-Za-z_][\w$]*)\s*\)\s*", expression, re.I
                            )
                            if expression
                            else None
                        )
                        valid_aggregation = (
                            effective_aggregation == "additive"
                            and len(refs) == 1
                            and match is not None
                            and match.group(1) == refs[0]
                        )
                    if (
                        valid_refs
                        and operator_arity_valid
                        and operator_consistent
                        and valid_aggregation
                    ):
                        merged["recalcular_de"] = list(refs)
                        if effective_operator == "ratio_of_sums" and match is not None:
                            # Keep the executable ratio-of-sums contract safe
                            # for an empty/zero denominator.
                            merged["formula"] = (
                                f"SUM({match.group(1)}) / NULLIF(SUM({match.group(2)}), 0)"
                            )
                        else:
                            merged["formula"] = expression
                        merged["agregacao"] = effective_aggregation
                        merged["formula_status"] = "schema_valid_unverified"
                        coverage_rows = [
                            item
                            for item in fields.get("formula_coverage", [])
                            if isinstance(item, dict) and item.get("column") in refs
                        ]
                        measured_rows = [
                            item for item in coverage_rows if item.get("status") == "measured"
                        ]
                        approved_domains = _approved_discriminator_domains(fields)
                        expected_discriminators = (
                            set(approved_domains) if approved_domains is not None else set()
                        )
                        coverage_complete = bool(refs) and bool(expected_discriminators)
                        for ref in refs:
                            operand_rows = [
                                item for item in coverage_rows if item.get("column") == ref
                            ]
                            for discriminator in expected_discriminators:
                                if not isinstance(discriminator, str):
                                    coverage_complete = False
                                    continue
                                matching_rows = [
                                    item
                                    for item in operand_rows
                                    if item.get("discriminator") == discriminator
                                ]
                                evidence = matching_rows[0] if matching_rows else None
                                if len(matching_rows) > 1 and any(
                                    item != evidence for item in matching_rows[1:]
                                ):
                                    coverage_complete = False
                                    continue
                                slices = evidence.get("slices", []) if evidence else []
                                expected_count = (
                                    evidence.get("expected_slice_count") if evidence else None
                                )
                                approved_ids = (
                                    approved_domains.get(discriminator)
                                    if approved_domains is not None
                                    else None
                                )
                                slice_ids = (
                                    {
                                        item["slice"]
                                        for item in slices
                                        if isinstance(item, dict)
                                        and isinstance(item.get("slice"), str)
                                    }
                                    if isinstance(slices, list)
                                    else set()
                                )
                                if (
                                    evidence is None
                                    or evidence.get("status") != "measured"
                                    or approved_ids is None
                                    or not _coverage_slices_complete(slices, expected_count)
                                    or slice_ids != approved_ids
                                ):
                                    coverage_complete = False
                        coverage_status = (
                            "complete"
                            if coverage_complete
                            else "partial"
                            if measured_rows
                            else "unverified"
                        )
                        merged["formula_contract"] = {
                            "operator": effective_operator,
                            "operands": list(refs),
                            "proposal_status": "proposed",
                            "schema_status": "valid",
                            "coverage_status": coverage_status,
                            "numerical_evidence_status": "not_measured",
                            "approval_status": "approved",
                        }
                    elif valid_refs and not expression:
                        # An operand-only override is still a proposal; without
                        # a supported operation/expression it is not executable
                        # and does not count as approved.
                        merged["formula_proposals"] = [
                            *merged["formula_proposals"],
                            {
                                "operator": explicit_operator,
                                "operands": list(refs),
                                "proposal_status": "proposed",
                                "schema_status": (
                                    "valid"
                                    if operator_arity_valid and operator_consistent
                                    else "invalid"
                                ),
                                "coverage_status": "unverified",
                                "numerical_evidence_status": "not_measured",
                                "approval_status": "not_approved",
                            },
                        ]
                        if not operator_arity_valid or not operator_consistent:
                            conflicts.append(
                                {
                                    "override_id": key,
                                    "column": name,
                                    "field": "formula",
                                    "reason": "formula_unverified_or_invalid",
                                }
                            )
                    else:
                        conflicts.append(
                            {
                                "override_id": key,
                                "column": name,
                                "field": "formula",
                                "reason": "formula_unverified_or_invalid",
                            }
                        )
                        safe_refs = (
                            [ref for ref in refs if isinstance(ref, str) and ref in obj.columns]
                            if isinstance(refs, list)
                            else []
                        )
                        merged["formula_proposals"] = [
                            *merged["formula_proposals"],
                            {
                                "operator": (
                                    effective_operator
                                    if effective_operator in {"sum", "ratio_of_sums"}
                                    else "unknown"
                                ),
                                "operands": safe_refs,
                                "proposal_status": "proposed",
                                "schema_status": "invalid",
                                "coverage_status": "unverified",
                                "numerical_evidence_status": "not_measured",
                                "approval_status": "not_approved",
                            },
                        ]
                        # Do not serve an unsafe formula inherited from either layer.
                if sm.get("recompute_candidates"):
                    merged["formula_candidates"] = sm["recompute_candidates"]
                    merged["formula_choice_status"] = sm.get("formula_choice_status", "unverified")
                    merged["formula_candidate_evidence"] = sm.get("formula_candidate_evidence", {})
                if columns is not None and name in requested:
                    merged["descricao"] = co.get(
                        "description", sm.get("description", meta.comment or "")
                    )
                columns_out.append(merged)
            if columns is not None:
                unknown = requested - set(obj.columns)
                for name in sorted(unknown):
                    conflicts.append(
                        {
                            "override_id": key,
                            "column": name,
                            "field": "requested_column",
                            "reason": "column_reference_missing",
                        }
                    )
                out["colunas"] = [c for c in columns_out if c["coluna"] in requested]
            else:
                out["colunas"] = [
                    {k: v for k, v in c.items() if k != "descricao"} for c in columns_out
                ]
            out["taxas_nunca_somar"] = [
                {
                    k: c[k]
                    for k in (
                        "coluna",
                        "recalcular_de",
                        "formula",
                        "agregacao",
                        "formula_status",
                    )
                    if k in c
                }
                for c in columns_out
                if c.get("papel") == "non_additive_measure" and c.get("recalcular_de")
            ]
            hierarchy_evidence = fields.get("hierarchy_evidence", [])
            hierarchy_details = _verified_hierarchy_details(
                fields.get("hierarchies", []), hierarchy_evidence, set(obj.columns)
            )
            out["hierarquias"] = [item["path"] for item in hierarchy_details]
            out["hierarchy_details"] = hierarchy_details
            out["hierarchy_evidence"] = hierarchy_evidence
            out["formula_coverage"] = _safe_formula_coverage(fields, set(obj.columns))
            # Recompute consistency at read time too, so persisted artifacts
            # written before this field existed receive the same review signal.
            # Human role/time overrides remain authoritative in the served view.
            temporal_conflicts = [
                dict(item)
                for item in fields.get("temporal_conflicts", [])
                if isinstance(item, dict)
            ]
            role_by_column = {item["coluna"]: item.get("papel") for item in columns_out}
            for column_name, meta in obj.columns.items():
                role = role_by_column.get(column_name)
                structural_temporal = any(
                    token in meta.data_type.upper() for token in ("DATE", "TIME", "TIMESTAMP")
                )
                if role is not None and structural_temporal != (role == "date"):
                    candidate = {
                        "column": column_name,
                        "kind": "structural_type_role_conflict",
                        "structural_type": meta.data_type,
                        "proposed_role": role,
                        "review_required": "true",
                    }
                    if candidate not in temporal_conflicts:
                        temporal_conflicts.append(candidate)
            effective_time_column = fields.get("time_column")
            if effective_time_column in obj.columns and not any(
                token in obj.columns[effective_time_column].data_type.upper()
                for token in ("DATE", "TIME", "TIMESTAMP")
            ):
                candidate = {
                    "column": effective_time_column,
                    "kind": "time_column_type_conflict",
                    "structural_type": obj.columns[effective_time_column].data_type,
                    "proposed_role": str(role_by_column.get(effective_time_column, "unknown")),
                    "review_required": "true",
                }
                if candidate not in temporal_conflicts:
                    temporal_conflicts.append(candidate)
            if effective_time_column in obj.columns and role_by_column.get(
                effective_time_column
            ) not in (
                None,
                "date",
            ):
                candidate = {
                    "column": effective_time_column,
                    "kind": "time_column_role_conflict",
                    "structural_type": obj.columns[effective_time_column].data_type,
                    "proposed_role": str(role_by_column[effective_time_column]),
                    "review_required": "true",
                }
                if candidate not in temporal_conflicts:
                    temporal_conflicts.append(candidate)
            for conflict in temporal_conflicts:
                conflict_column_key = conflict.get("column")
                if conflict_column_key in override.get("columns", {}) or (
                    conflict_column_key == effective_time_column and "time_column" in override
                ):
                    conflict["human_override_applied"] = "true"
            out["temporal_conflicts"] = temporal_conflicts
            out["discriminator_grain_evidence"] = fields.get("discriminator_grain_evidence", [])
            out["discriminator_evidence"] = [
                {
                    "column": item.column,
                    "discriminator": item.discriminator,
                    "key": item.key,
                    "value_type": item.value_type,
                    "rows": item.rows,
                    "present": item.present,
                    "status": item.status,
                }
                for item in obj.variant_keys
            ]
            details.append(out)

        relations, relation_conflicts = self._relations(set(objects))
        conflicts.extend(relation_conflicts)
        within, outside = [], []
        for rel in relations:
            pair = {rel.get("source"), rel.get("target")}
            full = pair <= set(objects)
            if full:
                within.append(
                    self._full_relation(rel, set(columns) if columns is not None else None)
                )
            elif pair & set(objects):
                outside.append(
                    self._short_relation(
                        rel, set(objects), set(columns) if columns is not None else None
                    )
                )
        outside = self._best_two_per_pair(outside)
        result = {
            "disponivel": True,
            "objetos": details,
            "cruzamentos_entre_eles": within,
            "cruzamentos_com_outros": outside,
            "override_conflicts": conflicts,
            "catalog_version": self._catalog_version,
            "override_revision": self._override_revision,
        }
        if self._stale:
            result["estado"] = "stale"
        return result

    def as_tool(self, objects=None, columns=None):
        """Return the single agent-tool callable (index or 1–3 object detail)."""

        def invoke(objects=None, columns=None):
            with self._lock:
                try:
                    if objects is None:
                        data = self.index()
                    else:
                        data = self.detail(objects, columns)
                    available = data.get("disponivel", True) if isinstance(data, dict) else True
                    status = (
                        "unavailable"
                        if not available
                        else data.get("estado", "fresh")
                        if isinstance(data, dict)
                        else "stale"
                        if self._stale
                        else "fresh"
                    )
                    result = {
                        "status": status,
                        "catalog_version": self._catalog_version,
                        "override_revision": self._override_revision,
                        "data": data,
                    }
                    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode(
                        "utf-8"
                    )
                    if len(encoded) > self._payload_budget_bytes:
                        return {
                            "status": "unavailable",
                            "catalog_version": self._catalog_version,
                            "override_revision": self._override_revision,
                            "data": {
                                "disponivel": False,
                                "motivo": "payload_budget_exceeded",
                                "payload_bytes": len(encoded),
                                "payload_budget_bytes": self._payload_budget_bytes,
                            },
                        }
                    return result
                except Exception as exc:
                    return {
                        "status": "unavailable",
                        "catalog_version": self._catalog_version,
                        "override_revision": self._override_revision,
                        "data": {
                            "disponivel": False,
                            "motivo": f"Catalog view unavailable ({safe_error_label(exc)})",
                        },
                    }

        # Old positional execution is intentionally removed in this alpha.
        if objects is not None or columns is not None:
            raise TypeError(
                "as_tool() is a callable factory; call the returned tool with arguments"
            )
        return invoke

    def _entity(self, key):
        entities = self._semantic.get("entities", {})
        item = entities.get(key, {}) if isinstance(entities, dict) else {}
        return item if isinstance(item, dict) else {}

    def _object_overrides(self):
        # `objects` is the implemented storage key; `entities` is the v0.2
        # wording. Support both without changing the stored human artifact.
        return {
            **self._overrides.get("objects", {}),
            **self._overrides.get("entities", {}),
        }

    def _relations(self, requested):
        snapshot = self._snapshot
        assert snapshot is not None
        generated = self._semantic.get("relationships", [])
        generated = generated if isinstance(generated, list) else []
        valid_generated = []
        for record in generated:
            if not isinstance(record, dict):
                continue
            row = dict(record)
            stored_guidance_signature = row.get("measure_guidance_signature")
            if isinstance(stored_guidance_signature, str):
                expected_guidance_signature = measure_guidance_signature(
                    row.get("source", ""),
                    row.get("target", ""),
                    self._semantic.get("entities", {}),
                    self._object_overrides(),
                )
                if stored_guidance_signature != expected_guidance_signature:
                    row["measure_guidance"] = []
                    row["measure_guidance_status"] = "stale"
                    row["caution"] = (
                        row.get("caution", "") + "; " if row.get("caution") else ""
                    ) + ("measure guidance is stale after semantic changes; revalidate before use")
            elif row.get("measure_guidance"):
                # Legacy records cannot prove which roles, formulas, or grain
                # supported their recommendation. Fail closed instead of
                # presenting unverifiable advice as current.
                row["measure_guidance"] = []
                row["measure_guidance_status"] = "unverified"
                row["caution"] = (row.get("caution", "") + "; " if row.get("caution") else "") + (
                    "measure guidance has no semantic basis signature; revalidate before use"
                )
            aggregation_signature = row.get("aggregation_guidance_signature")
            expected_aggregation_signature = measure_guidance_signature(
                row.get("source", ""),
                row.get("target", ""),
                self._semantic.get("entities", {}),
                self._object_overrides(),
            )
            row = suppress_unverified_preaggregation_advice(
                row,
                basis_changed=aggregation_signature != expected_aggregation_signature,
            )
            if row.get("verdict") not in {
                "accepted",
                "warning_many_to_many",
                "warning_one_to_many",
                "warning_row_multiplication",
            }:
                row["served"] = False
            valid_generated.append(row)
        human = self._overrides.get("relationships", [])
        human_by_pair = defaultdict(list)
        conflicts = []
        for rel in human:
            src, dst = rel.get("source"), rel.get("target")
            bad = src not in snapshot.objects or dst not in snapshot.objects
            if bad:
                conflicts.append(
                    {"override_id": rel.get("id"), "reason": "object_reference_missing"}
                )
            else:
                bad = any(
                    c not in snapshot.objects[src].columns for c in rel.get("source_columns", [])
                ) or any(
                    c not in snapshot.objects[dst].columns for c in rel.get("target_columns", [])
                )
            if bad:
                conflicts.append(
                    {"override_id": rel.get("id"), "reason": "column_reference_missing"}
                )
                if rel.get("type") != "forbidden":
                    continue
            token = frozenset((src, dst))
            human_by_pair[token].append((rel, bad))
        result = []
        forbidden_pairs = {
            pair
            for pair, items in human_by_pair.items()
            if any(item.get("type") == "forbidden" for item, _ in items)
        }
        # Any human declaration owns the pair. Generated records are retained
        # only as validation evidence for an exact key mapping below.
        for rel in valid_generated:
            token = frozenset((rel.get("source"), rel.get("target")))
            if token not in human_by_pair:
                result.append(rel)
        for token, items in human_by_pair.items():
            for override, bad in items:
                src, dst = override.get("source"), override.get("target")
                row = {
                    "id": override.get("id"),
                    "type": override.get("type"),
                    "source": src,
                    "target": dst,
                    "source_keys": override.get("source_columns", []),
                    "target_keys": override.get("target_columns", []),
                    "origin": "override",
                    "metrics": {},
                    "caution": override.get("reason"),
                    "served": False,
                    "verdict": "not_checked",
                }
                if override.get("type") == "forbidden":
                    row["verdict"] = "forbidden"
                elif bad:
                    row["verdict"] = "conflicted"
                    row["caution"] = (
                        "Human relationship references changed schema; review required."
                    )
                elif token in forbidden_pairs:
                    row["caution"] = (
                        (row["caution"] + "; ") if row["caution"] else ""
                    ) + "suppressed by a forbidden human relationship for this object pair"
                result.append(row)
        return result, conflicts

    @staticmethod
    def _full_relation(rel, requested_columns=None):
        metrics = rel.get("metrics") if isinstance(rel.get("metrics"), dict) else {}
        measure_guidance = rel.get("measure_guidance", [])
        if not isinstance(measure_guidance, list):
            measure_guidance = []
        if requested_columns is not None:
            measure_guidance = [
                item
                for item in measure_guidance
                if isinstance(item, dict) and item.get("column") in requested_columns
            ]
        return {
            "id": rel.get("id"),
            "tipo": rel.get("type"),
            "origem": rel.get("source"),
            "destino": rel.get("target"),
            "chaves_origem": rel.get("source_keys", []),
            "chaves_destino": rel.get("target_keys", []),
            "condicoes": rel.get("conditions", []),
            "veredito": rel.get("verdict"),
            "match": metrics.get("source_match_rate"),
            "match_destino": metrics.get("target_match_rate"),
            "chaves_distintas_origem": metrics.get("source_distinct_keys"),
            "chaves_distintas_destino": metrics.get("target_distinct_keys"),
            "chaves_correspondentes": metrics.get("matched_keys"),
            "linhas_nulas_origem": metrics.get("source_null_key_rows"),
            "linhas_nulas_destino": metrics.get("target_null_key_rows"),
            "cardinalidade": metrics.get("cardinality"),
            "fanout": metrics.get("fanout"),
            "fanout_origem": metrics.get("source_fanout"),
            "fanout_destino": metrics.get("target_fanout"),
            "origem_preservada": metrics.get("source_side_preserved"),
            "destino_preservado": metrics.get("target_side_preserved"),
            "agregar_antes": rel.get("aggregate_first"),
            "aggregation_safety": rel.get("aggregation_safety"),
            "orientacao_medidas": measure_guidance,
            "orientacao_medidas_status": rel.get("measure_guidance_status", "current"),
            "anotacoes_llm_status": _llm_annotations_status(rel),
            "cuidado": rel.get("caution"),
            "serve_para": rel.get("answers", []),
            "servida": rel.get("served", False),
        }

    @staticmethod
    def _short_relation(rel, requested, requested_columns=None):
        metrics = rel.get("metrics") if isinstance(rel.get("metrics"), dict) else {}
        counterpart = rel.get("target") if rel.get("source") in requested else rel.get("source")
        measure_guidance = rel.get("measure_guidance", [])
        if not isinstance(measure_guidance, list):
            measure_guidance = []
        if requested_columns is not None:
            measure_guidance = [
                item
                for item in measure_guidance
                if isinstance(item, dict) and item.get("column") in requested_columns
            ]
        return {
            "com": counterpart,
            "tipo": rel.get("type"),
            "chaves": [rel.get("source_keys", []), rel.get("target_keys", [])],
            "cardinalidade": metrics.get("cardinality"),
            "so_quando": rel.get("conditions", []),
            "veredito": rel.get("verdict"),
            "aggregation_safety": rel.get("aggregation_safety"),
            "orientacao_medidas": measure_guidance,
            "orientacao_medidas_status": rel.get("measure_guidance_status", "current"),
            "anotacoes_llm_status": _llm_annotations_status(rel),
            "match": metrics.get("source_match_rate"),
            "match_destino": metrics.get("target_match_rate"),
            "fanout": metrics.get("fanout"),
            "fanout_origem": metrics.get("source_fanout"),
            "fanout_destino": metrics.get("target_fanout"),
            "origem_preservada": metrics.get("source_side_preserved"),
            "destino_preservado": metrics.get("target_side_preserved"),
            "servida": rel.get("served", False),
            "_par": tuple(sorted((str(rel.get("source")), str(rel.get("target"))))),
        }

    @staticmethod
    def _best_two_per_pair(relations):
        groups: defaultdict[Any, list[dict[str, Any]]] = defaultdict(list)
        for rel in relations:
            groups[rel.get("_par")].append(rel)
        result: list[dict[str, Any]] = []
        for items in groups.values():
            items.sort(
                key=lambda r: (
                    r.get("veredito") != "accepted",
                    r.get("fanout") if isinstance(r.get("fanout"), (int, float)) else float("inf"),
                    r.get("tipo") == "lineage",
                )
            )
            result.extend({k: v for k, v in item.items() if k != "_par"} for item in items[:2])
        return result
