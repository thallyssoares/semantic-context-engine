"""Build-time relationship candidates and evidence-based validation."""

from __future__ import annotations

import math
import json
import hashlib
import re
from typing import AbstractSet
from semantic_context_engine.sources.base import (
    RelationshipAggregateSource,
    SourceCapabilities,
)
from semantic_context_engine.domain_contracts import RelationshipMetricsContract
from semantic_context_engine.errors import (
    AggregateQueryBudgetExceeded,
    AggregateQueryExecutionError,
    UnsupportedCapabilityError,
    safe_error_label,
)


def _norm(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def temporal_candidates(structural) -> list[str]:
    return sorted(
        name
        for name, column in structural.columns.items()
        if "DATE" in column.data_type.upper() or "TIME" in column.data_type.upper()
    )


def candidate_identity(candidate: dict) -> str:
    """Return a stable, orientation-preserving identity for a relation candidate."""
    identity = {
        key: candidate.get(key)
        for key in (
            "source",
            "target",
            "type",
            "source_keys",
            "target_keys",
            "transformations",
            "conditions",
        )
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "rel_" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _measure_guidance(
    object_key: str,
    entity: dict,
    join_keys: list[str],
    *,
    side_preserved: bool,
    match_rate: float,
) -> list[dict]:
    """Describe per-measure handling without promoting proposed roles to truth."""
    columns = entity.get("columns", [])
    if not isinstance(columns, list):
        return []
    grain_check = entity.get("grain_check", {})
    grain_verified = isinstance(grain_check, dict) and grain_check.get("status") in {
        "verified",
        "corrected",
    }
    verified_grain = entity.get("grain", [])
    grain_covers_join_keys = (
        grain_verified
        and isinstance(verified_grain, list)
        and bool(join_keys)
        and set(join_keys) <= set(verified_grain)
    )
    guidance = []
    for column in columns:
        if not isinstance(column, dict):
            continue
        name, role = column.get("name"), column.get("role")
        if not isinstance(name, str) or role not in {"additive_measure", "non_additive_measure"}:
            continue
        row = {
            "object": object_key,
            "column": name,
            "role": role,
            "role_evidence": "semantic_proposal_requires_review",
            "join_keys": list(join_keys),
            "consumer_target_grain": "not_requested",
        }
        if role == "additive_measure":
            condition_met = grain_covers_join_keys and side_preserved and match_rate == 1.0
            row.update(
                {
                    "status": "conditional" if condition_met else "not_established",
                    "treatment": (
                        "sum_only_after_confirming_target_grain_and_join_keys"
                        if condition_met
                        else "preaggregate_separately_or_do_not_sum_after_join"
                    ),
                    "reason": (
                        "verified grain, full key coverage, and row preservation support a "
                        "conditional additive recommendation"
                        if condition_met
                        else "verified grain covering the join keys, full key coverage, or "
                        "row preservation is not established"
                    ),
                }
            )
        else:
            selected = column.get("recompute_from", [])
            formula_state = column.get("formula_choice_status", "unverified")
            operator = column.get("formula_operator", "unknown")
            proposals = column.get("formula_proposals", [])
            if operator == "unknown" and isinstance(proposals, list):
                matching = [
                    proposal
                    for proposal in proposals
                    if isinstance(proposal, dict)
                    and proposal.get("operands") == selected
                    and proposal.get("approval_status") in {"approved", "human_approved"}
                ]
                if len(matching) == 1:
                    operator = matching[0].get("operator", "unknown")
            if (
                formula_state in {"unique_full_coverage", "human_approved"}
                and isinstance(selected, list)
                and selected
            ):
                row.update(
                    {
                        "status": "review_required",
                        "treatment": "recompute_from_selected_additive_operands_after_formula_review",
                        "operands": list(selected),
                        "operator": operator if operator in {"sum", "ratio_of_sums"} else "unknown",
                        "reason": "coverage supports operand availability, not business formula correctness",
                    }
                )
            else:
                row.update(
                    {
                        "status": "not_established",
                        "treatment": "do_not_sum_or_average",
                        "reason": "no uniquely covered, reviewed recomputation formula is available",
                    }
                )
        guidance.append(row)
    return guidance


def _effective_measure_entity(entity: dict, object_override: dict) -> dict:
    """Apply human semantic fields for advice without changing measured evidence."""
    effective = dict(entity)
    columns = [dict(item) for item in entity.get("columns", []) if isinstance(item, dict)]
    by_name = {item.get("name"): item for item in columns}
    if isinstance(object_override.get("grain"), list):
        if object_override["grain"] != entity.get("grain", []):
            effective["grain_check"] = {"status": "unverified"}
        effective["grain"] = list(object_override["grain"])
    for column_name, override in object_override.get("columns", {}).items():
        if not isinstance(override, dict) or column_name not in by_name:
            continue
        column = by_name[column_name]
        if "role" in override:
            column["role"] = override["role"]
        formula = override.get("formula", {})
        formula = formula if isinstance(formula, dict) else {}
        recompute_from = formula.get("recompute_from", override.get("recompute_from"))
        if isinstance(recompute_from, list):
            column["recompute_from"] = list(recompute_from)
            column["formula_choice_status"] = "human_approved"
        aggregation = formula.get("aggregation")
        if aggregation == "ratio_of_sums":
            column["formula_operator"] = "ratio_of_sums"
        elif aggregation == "additive" and formula.get("expression"):
            column["formula_operator"] = "sum"
        if isinstance(formula.get("operator"), str):
            column["formula_operator"] = formula["operator"]
    effective["columns"] = columns
    return effective


def measure_guidance_signature(
    source_key: str,
    target_key: str,
    entities: dict,
    object_overrides: dict,
) -> str:
    """Fingerprint only semantic inputs used by conditional measure advice."""
    relevant = {}
    for key in (source_key, target_key):
        entity = entities.get(key, {}) if isinstance(entities, dict) else {}
        override = object_overrides.get(key, {}) if isinstance(object_overrides, dict) else {}
        effective = _effective_measure_entity(entity, override)
        relevant[key] = {
            "grain": effective.get("grain", []),
            "grain_check": effective.get("grain_check", {}),
            "columns": [
                {
                    "name": item.get("name"),
                    "role": item.get("role"),
                    "recompute_from": item.get("recompute_from", []),
                    "formula_choice_status": item.get("formula_choice_status", "unverified"),
                    "formula_operator": item.get("formula_operator", "unknown"),
                    "formula_proposals": item.get("formula_proposals", []),
                }
                for item in effective.get("columns", [])
                if isinstance(item, dict)
            ],
        }
    encoded = json.dumps(relevant, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def suppress_unverified_preaggregation_advice(
    relationship: dict,
    *,
    basis_changed: bool,
) -> dict:
    """Withdraw legacy pre-aggregation advice without discarding join evidence.

    A matching semantic signature only proves that the semantic inputs have not
    changed; it does not establish measure-specific safety or a consumer grain.
    """
    result = dict(relationship)
    safety = result.get("aggregation_safety")
    safety = dict(safety) if isinstance(safety, dict) else {}
    has_advice = bool(
        result.get("aggregate_first")
        or result.get("recommended_preaggregation")
        or safety.get("recommended_preaggregation")
    )
    if not has_advice:
        if basis_changed and safety and result.get("aggregation_guidance_signature"):
            safety["status"] = "stale"
            safety["reason"] = "semantic basis changed; prior safety assessment is stale"
            result["aggregation_safety"] = safety
        return result

    result["aggregate_first"] = None
    result["recommended_preaggregation"] = None
    safety.update(
        {
            "status": "stale" if basis_changed else "not_established",
            "recommended_preaggregation": None,
            "measure_specific_safety": "not_established",
            "reason": (
                "legacy pre-aggregation advice was withdrawn because the semantic basis changed"
                if basis_changed
                else "legacy pre-aggregation advice does not establish measure-specific safety"
            ),
        }
    )
    result["aggregation_safety"] = safety

    caution = result.get("caution")
    if isinstance(caution, str) and caution:
        obsolete = "; any pre-aggregation hint is conditional and does not establish measure-specific safety"
        if caution.endswith(obsolete):
            caution = caution[: -len(obsolete)]
        notice = (
            "legacy pre-aggregation advice withdrawn; measure-specific safety is not established"
        )
        if notice not in caution:
            result["caution"] = f"{caution}; {notice}" if caution else notice
    return result


def refreshed_measure_guidance(
    relation: dict,
    entities: dict,
    object_overrides: dict,
    min_match_rate: float,
) -> list[dict]:
    """Rebuild advice from unchanged measured metrics and current semantics."""
    metrics = relation.get("metrics", {})
    if (
        relation.get("type") not in {"join", "temporal"}
        or relation.get("verdict") == "below_threshold"
        or metrics.get("normalization_collision")
        or not isinstance(metrics.get("source_match_rate"), (int, float))
        or not isinstance(metrics.get("target_match_rate"), (int, float))
        or min(metrics["source_match_rate"], metrics["target_match_rate"]) <= min_match_rate
    ):
        return []
    source_key, target_key = relation.get("source"), relation.get("target")
    if not isinstance(source_key, str) or not isinstance(target_key, str):
        return []
    source_entity = _effective_measure_entity(
        entities.get(source_key, {}), object_overrides.get(source_key, {})
    )
    target_entity = _effective_measure_entity(
        entities.get(target_key, {}), object_overrides.get(target_key, {})
    )
    source_preserved = metrics.get("source_side_preserved")
    target_preserved = metrics.get("target_side_preserved")
    if not isinstance(source_preserved, bool):
        source_preserved = metrics.get("source_fanout", metrics.get("fanout", 1)) <= 1
    if not isinstance(target_preserved, bool):
        target_preserved = metrics.get("target_fanout", 1) <= 1
    source_keys = relation.get("source_keys") or []
    target_keys = relation.get("target_keys") or []
    return _measure_guidance(
        source_key,
        source_entity,
        source_keys,
        side_preserved=source_preserved,
        match_rate=metrics["source_match_rate"],
    ) + _measure_guidance(
        target_key,
        target_entity,
        target_keys,
        side_preserved=target_preserved,
        match_rate=metrics["target_match_rate"],
    )


def deterministic_candidates(objects: dict) -> list[dict]:
    """Generate name and declared-constraint candidates (D19/D24/D25)."""
    keys = list(objects)
    candidates = []
    for i, left_key in enumerate(keys):
        left = objects[left_key]
        for right_key in keys[i + 1 :]:
            right = objects[right_key]
            left_cols: dict[str, list[str]] = {}
            right_cols: dict[str, list[str]] = {}
            for name in left.columns:
                normalized = _norm(name)
                if normalized:
                    left_cols.setdefault(normalized, []).append(name)
            for name in right.columns:
                normalized = _norm(name)
                if normalized:
                    right_cols.setdefault(normalized, []).append(name)
            # A normalized name is safe only when it identifies one real
            # column on each side. Never pick an arbitrary collision winner.
            matches = [
                (names[0], right_cols[normalized][0])
                for normalized, names in left_cols.items()
                if len(names) == 1 and len(right_cols.get(normalized, [])) == 1
            ]
            temporal = []
            entities = []
            for source_col, target_col in matches:
                source_type = left.columns[source_col].data_type.upper()
                target_type = right.columns[target_col].data_type.upper()
                source_time = "DATE" in source_type or "TIME" in source_type
                target_time = "DATE" in target_type or "TIME" in target_type
                if source_time and target_time:
                    temporal.append((source_col, target_col))
                elif source_time != target_time:
                    # Incompatible semantic key types are not guessed from names.
                    continue
                else:
                    entities.append((source_col, target_col))
            if entities:
                candidates.append(
                    {
                        "source": left_key,
                        "target": right_key,
                        "source_keys": [p[0] for p in entities],
                        "target_keys": [p[1] for p in entities],
                        "origin": "deterministic",
                        "type": "join",
                    }
                )
                if temporal:
                    composite = entities + temporal
                    candidates.append(
                        {
                            "source": left_key,
                            "target": right_key,
                            "source_keys": [p[0] for p in composite],
                            "target_keys": [p[1] for p in composite],
                            "origin": "deterministic",
                            "type": "temporal",
                        }
                    )
                elif len(temporal_candidates(left)) == 1 and len(temporal_candidates(right)) == 1:
                    source_time_column = temporal_candidates(left)[0]
                    target_time_column = temporal_candidates(right)[0]
                    composite = entities + [(source_time_column, target_time_column)]
                    candidates.append(
                        {
                            "source": left_key,
                            "target": right_key,
                            "source_keys": [p[0] for p in composite],
                            "target_keys": [p[1] for p in composite],
                            "transformations": [
                                {"source_transform": "identity", "target_transform": "identity"}
                                for _ in entities
                            ]
                            + [{"source_transform": "month", "target_transform": "identity"}],
                            "origin": "deterministic",
                            "type": "temporal",
                        }
                    )

            # Approved JSON scalar keys can extend an entity-key match. The
            # discriminator condition keeps observed key evidence in scope.
            if entities:
                for variant in getattr(left, "variant_keys", []):
                    if variant.status not in {"complete", "partial"} or variant.present <= 0:
                        continue
                    base_name = variant.key.rsplit(".", 1)[-1]
                    normalized = _norm(base_name)
                    targets = [name for name in right.columns if _norm(name) == normalized]
                    if not normalized or len(targets) != 1:
                        continue
                    if "=" not in variant.discriminator:
                        continue
                    discriminator, discriminator_value = variant.discriminator.split("=", 1)
                    source_json_column = variant.column
                    if source_json_column in [pair[0] for pair in entities]:
                        continue
                    target_column = targets[0]
                    source_json_value = variant.value_type.upper()
                    target_type = right.columns[target_column].data_type.upper()
                    source_numeric = any(
                        t in source_json_value
                        for t in ("INT", "DECIMAL", "NUMERIC", "DOUBLE", "FLOAT")
                    )
                    target_numeric = any(
                        t in target_type
                        for t in ("INT", "DECIMAL", "NUMERIC", "NUMBER", "DOUBLE", "FLOAT", "REAL")
                    )
                    source_text = any(t in source_json_value for t in ("VARCHAR", "STRING", "TEXT"))
                    target_text = any(
                        t in target_type for t in ("CHAR", "TEXT", "STRING", "VARCHAR")
                    )
                    if source_numeric != target_numeric or source_text != target_text:
                        continue
                    mappings = entities + [(source_json_column, target_column)]
                    candidates.append(
                        {
                            "source": left_key,
                            "target": right_key,
                            "source_keys": [pair[0] for pair in mappings],
                            "target_keys": [pair[1] for pair in mappings],
                            "transformations": [
                                {"source_transform": "identity", "target_transform": "identity"}
                                for _ in entities
                            ]
                            + [
                                {
                                    "source_transform": "json_path",
                                    "source_path": variant.key,
                                    "target_transform": "identity",
                                }
                            ],
                            "conditions": [
                                {
                                    "side": "source",
                                    "column": discriminator,
                                    "operator": "eq",
                                    "value": discriminator_value,
                                }
                            ],
                            "origin": "deterministic",
                            "type": "join",
                        }
                    )
    # D28 lineage matches SCHEMA.OBJECT across databases; it is surfaced as
    # structural evidence only and validate_candidates never scans it.
    by_schema_object = {
        ".".join(obj.fqn.upper().split(".")[-2:]): key for key, obj in objects.items()
    }
    suffix_groups: dict[str, list[tuple[str, str]]] = {}
    for key, obj in objects.items():
        parts = obj.fqn.upper().split(".")
        if len(parts) >= 3:
            suffix_groups.setdefault(".".join(parts[-2:]), []).append((key, parts[0]))
    for group in suffix_groups.values():
        for i, (left, left_catalog) in enumerate(group):
            for right, right_catalog in group[i + 1 :]:
                if left_catalog != right_catalog:
                    candidates.append(
                        {
                            "source": left,
                            "target": right,
                            "source_keys": [],
                            "target_keys": [],
                            "origin": "lineage",
                            "type": "lineage",
                            "environment_mismatch": True,
                        }
                    )
    for source_key, obj in objects.items():
        for dep in getattr(obj, "dependencies", set()) or ():
            suffix = ".".join(str(dep).upper().split(".")[-2:])
            target_key = by_schema_object.get(suffix)
            if target_key and source_key != target_key:
                candidates.append(
                    {
                        "source": source_key,
                        "target": target_key,
                        "source_keys": [],
                        "target_keys": [],
                        "origin": "lineage",
                        "type": "lineage",
                    }
                )
    # D19: constraints are evidence, never verdicts. Only explicit allowlisted
    # targets with existing, unique key columns become candidates; validation
    # still runs through validate_candidates and the aggregate Source method.
    for source_key, obj in objects.items():
        for constraint in getattr(obj, "declared_constraints", []) or []:
            if not isinstance(constraint, dict) or constraint.get("type") != "foreign_key":
                continue
            target_key = constraint.get("target")
            source_keys = constraint.get("columns")
            target_keys = constraint.get("target_columns")
            if (
                target_key not in objects
                or not isinstance(source_keys, list)
                or not isinstance(target_keys, list)
                or not source_keys
                or len(source_keys) != len(target_keys)
                or len(set(source_keys)) != len(source_keys)
                or len(set(target_keys)) != len(target_keys)
                or any(k not in obj.columns for k in source_keys)
                or any(k not in objects[target_key].columns for k in target_keys)
            ):
                continue
            candidates.append(
                {
                    "source": source_key,
                    "target": target_key,
                    "source_keys": list(source_keys),
                    "target_keys": list(target_keys),
                    "origin": "declared",
                    "type": "join",
                }
            )
    # If name inference and a constraint describe the same directed key pair,
    # keep one candidate and retain the declared provenance.
    unique: dict[tuple[object, ...], dict] = {}
    for candidate in candidates:
        signature = (
            candidate.get("source"),
            candidate.get("target"),
            tuple(candidate.get("source_keys", [])),
            tuple(candidate.get("target_keys", [])),
            candidate.get("type"),
        )
        existing = unique.get(signature)
        if existing is None or candidate.get("origin") == "declared":
            unique[signature] = candidate
    return list(unique.values())


def validate_candidates(
    source,
    objects: dict,
    candidates: list[dict],
    *,
    min_match_rate: float,
    query_budget_per_pair: int,
    forbidden_pairs: AbstractSet[frozenset[str]] = frozenset(),
    entities: dict | None = None,
) -> list[dict]:
    """Validate each candidate through source aggregate capability; proposals never self-approve."""
    results = []
    # This public helper accepts batches as well as the pipeline's one-item
    # resumable calls. Keep the pair budget here too so callers cannot bypass
    # the configured limit by passing several candidates for the same pair.
    statements_by_pair: dict[frozenset[str], int] = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            results.append(
                {
                    "verdict": "not_checked",
                    "served": False,
                    "metrics": {},
                    "caution": "invalid relationship candidate; aggregate query skipped",
                }
            )
            continue
        left_key, right_key = candidate.get("source"), candidate.get("target")
        if (
            not isinstance(left_key, str)
            or not isinstance(right_key, str)
            or left_key not in objects
            or right_key not in objects
        ):
            results.append(
                {
                    **candidate,
                    "verdict": "not_checked",
                    "served": False,
                    "metrics": {},
                    "caution": "relationship references an unknown object; aggregate query skipped",
                }
            )
            continue
        pair = frozenset((left_key, right_key))
        candidate_key_names = candidate.get("source_keys")
        id_keys = candidate_key_names if isinstance(candidate_key_names, list) else []
        base = {
            **candidate,
            "id": f"{left_key}__{right_key}__" + "_".join(str(k) for k in id_keys),
            "conditions": candidate.get("conditions", []),
            "aggregate_first": None,
            "answers": [],
            "caution": "",
            "served": False,
            "metrics": {},
            "verdict": "not_checked",
        }
        if left_key == right_key:
            base["caution"] = "self-relationships are unsupported; aggregate query skipped"
            results.append(base)
            continue
        if pair in forbidden_pairs:
            base.update({"verdict": "rejected", "caution": "forbidden by human override"})
            results.append(base)
            continue
        conditions = candidate.get("conditions", [])
        if not isinstance(conditions, list):
            base["caution"] = "invalid relationship conditions; aggregate query skipped"
            results.append(base)
            continue
        valid_conditions = True
        for condition in conditions:
            if not isinstance(condition, dict) or set(condition) - {
                "side",
                "column",
                "operator",
                "value",
            }:
                valid_conditions = False
                break
            side, column, operator = (
                condition.get("side"),
                condition.get("column"),
                condition.get("operator"),
            )
            target_obj = (
                objects[left_key]
                if side == "source"
                else objects[right_key]
                if side == "target"
                else None
            )
            value = condition.get("value")
            if (
                target_obj is None
                or not isinstance(column, str)
                or column not in target_obj.columns
                or operator not in {"eq", "in", "is_null", "not_null"}
                or (operator == "eq" and (isinstance(value, (dict, list)) or value is None))
                or (
                    operator == "in"
                    and (
                        not isinstance(value, list)
                        or not value
                        or len(value) > 16
                        or any(isinstance(v, (dict, list)) or v is None for v in value)
                    )
                )
                or (operator in {"is_null", "not_null"} and value is not None)
            ):
                valid_conditions = False
                break
            approval_key = left_key if side == "source" else right_key
            approval_check = getattr(source, "condition_is_approved", None)
            if not callable(approval_check) or not approval_check(approval_key, condition):
                valid_conditions = False
                break
        if not valid_conditions:
            base["caution"] = (
                "invalid or unsupported relationship condition; aggregate query skipped"
            )
            results.append(base)
            continue
        if candidate.get("type") == "lineage":
            base.update(
                {
                    "origin": "lineage",
                    "verdict": "not_checked",
                    "caution": "lineage is structural evidence, not data validation",
                }
            )
            left_fqn = objects[left_key].fqn.upper().split(".")
            right_fqn = objects[right_key].fqn.upper().split(".")
            base["environment_mismatch"] = candidate.get("environment_mismatch", False) or (
                len(left_fqn) >= 2
                and len(right_fqn) >= 2
                and left_fqn[-2:] == right_fqn[-2:]
                and left_fqn[0] != right_fqn[0]
            )
            if base["environment_mismatch"]:
                base["caution"] += "; environment_mismatch"
            results.append(base)
            continue
        source_keys = candidate.get("source_keys")
        target_keys = candidate.get("target_keys")
        if (
            not isinstance(source_keys, list)
            or not isinstance(target_keys, list)
            or not source_keys
            or len(source_keys) != len(target_keys)
            or not all(isinstance(key, str) for key in source_keys + target_keys)
            or len(set(source_keys)) != len(source_keys)
            or len(set(target_keys)) != len(target_keys)
            or any(key not in objects[left_key].columns for key in source_keys)
            or any(key not in objects[right_key].columns for key in target_keys)
        ):
            base["caution"] = (
                "invalid or duplicate relationship key columns; aggregate query skipped"
            )
            results.append(base)
            continue

        raw_transforms = candidate.get("transformations") or []
        transforms = []
        if not isinstance(raw_transforms, list) or (
            raw_transforms and len(raw_transforms) != len(source_keys)
        ):
            base["caution"] = "invalid relationship key transformations; aggregate query skipped"
            results.append(base)
            continue
        invalid_transform = False

        def category(dtype: str) -> str:
            upper = dtype.upper()
            if any(kind in upper for kind in ("DATE", "TIME")):
                return "temporal"
            if any(
                kind in upper
                for kind in ("INT", "DECIMAL", "NUMERIC", "NUMBER", "FLOAT", "DOUBLE", "REAL")
            ):
                return "numeric"
            if any(kind in upper for kind in ("CHAR", "TEXT", "STRING", "VARCHAR")):
                return "text"
            return "other"

        def approved_json_path(obj, column: str, path: str, side: str) -> str | None:
            if not re.fullmatch(
                r"(?:\$\.)?[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*", path
            ):
                return None
            normalized = path if path.startswith("$.") else "$." + path
            evidence = [
                item
                for item in getattr(obj, "variant_keys", [])
                if item.column == column
                and item.status in {"complete", "partial"}
                and item.present > 0
                and (item.key if item.key.startswith("$.") else "$." + item.key) == normalized
            ]
            if not evidence:
                return None
            slices_by_discriminator: dict[str, set[str]] = {}
            for item in evidence:
                if "=" in item.discriminator:
                    disc, value = item.discriminator.split("=", 1)
                    slices_by_discriminator.setdefault(disc, set()).add(value)
            condition_values: set[str] = set()
            for condition in conditions:
                if condition.get("side") != side:
                    continue
                for discriminator, values in slices_by_discriminator.items():
                    if condition.get("column") == discriminator:
                        if condition.get("operator") == "eq":
                            condition_values.add(str(condition.get("value")))
                        elif condition.get("operator") == "in":
                            condition_values.update(
                                str(value) for value in condition.get("value", [])
                            )
            return (
                normalized
                if any(condition_values & values for values in slices_by_discriminator.values())
                else None
            )

        for index, item in enumerate(raw_transforms):
            if not isinstance(item, dict) or set(item) - {
                "source_transform",
                "target_transform",
                "source_path",
                "target_path",
            }:
                invalid_transform = True
                break
            source_transform = item.get("source_transform", "identity")
            target_transform = item.get("target_transform", "identity")
            if source_transform not in {
                "identity",
                "date",
                "month",
                "json_path",
            } or target_transform not in {"identity", "date", "month", "json_path"}:
                invalid_transform = True
                break
            normalized_item = {
                "source_transform": source_transform,
                "target_transform": target_transform,
            }
            if source_transform == "json_path":
                path = item.get("source_path")
                approved = (
                    approved_json_path(objects[left_key], source_keys[index], path, "source")
                    if isinstance(path, str)
                    else None
                )
                if approved is None:
                    invalid_transform = True
                    break
                normalized_item["source_path"] = approved
            elif item.get("source_path") is not None:
                invalid_transform = True
                break
            if target_transform == "json_path":
                path = item.get("target_path")
                approved = (
                    approved_json_path(objects[right_key], target_keys[index], path, "target")
                    if isinstance(path, str)
                    else None
                )
                if approved is None:
                    invalid_transform = True
                    break
                normalized_item["target_path"] = approved
            elif item.get("target_path") is not None:
                invalid_transform = True
                break

            def transformed_category(obj, column, transform, path):
                if transform in {"date", "month"}:
                    return "temporal"
                if transform != "json_path":
                    return category(obj.columns[column].data_type)
                for evidence in getattr(obj, "variant_keys", []):
                    evidence_path = (
                        evidence.key if evidence.key.startswith("$.") else "$." + evidence.key
                    )
                    if evidence.column == column and evidence_path == path:
                        return category(evidence.value_type)
                return "other"

            if transformed_category(
                objects[left_key],
                source_keys[index],
                source_transform,
                normalized_item.get("source_path"),
            ) != transformed_category(
                objects[right_key],
                target_keys[index],
                target_transform,
                normalized_item.get("target_path"),
            ):
                invalid_transform = True
                break
            if (
                source_transform in {"date", "month"}
                and category(objects[left_key].columns[source_keys[index]].data_type) != "temporal"
            ):
                invalid_transform = True
                break
            if (
                target_transform in {"date", "month"}
                and category(objects[right_key].columns[target_keys[index]].data_type) != "temporal"
            ):
                invalid_transform = True
                break
            transforms.append(normalized_item)
        if invalid_transform:
            base["caution"] = (
                "invalid or unapproved relationship transformation; aggregate query skipped"
            )
            results.append(base)
            continue
        source_temporal = all(
            any(tag in objects[left_key].columns[key].data_type.upper() for tag in ("DATE", "TIME"))
            for key in source_keys
        )
        target_temporal = all(
            any(
                tag in objects[right_key].columns[key].data_type.upper() for tag in ("DATE", "TIME")
            )
            for key in target_keys
        )
        if source_temporal and target_temporal:
            base["caution"] = "time-only relationship keys are unsupported; aggregate query skipped"
            results.append(base)
            continue
        capabilities = getattr(source, "capabilities", None)
        if (
            query_budget_per_pair < 1
            or not isinstance(capabilities, SourceCapabilities)
            or not capabilities.relationship_aggregate
        ):
            base["caution"] = (
                "aggregate_validation_unavailable_or_budget_zero"
                if query_budget_per_pair < 1
                else "unsupported_capability"
            )
            results.append(base)
            continue
        if transforms and not capabilities.relationship_key_transforms:
            base["caution"] = "unsupported_capability"
            results.append(base)
            continue
        if not isinstance(source, RelationshipAggregateSource):
            base["caution"] = safe_error_label(UnsupportedCapabilityError())
            results.append(base)
            continue
        pair = frozenset((left_key, right_key))
        used = statements_by_pair.get(pair, 0)
        remaining = query_budget_per_pair - used
        if remaining <= 0:
            base["caution"] = "aggregate_query_budget_exhausted"
            results.append(base)
            continue
        try:
            counted = getattr(source, "relationship_metrics_counted", None)
            call_kwargs = {}
            if conditions:
                call_kwargs["conditions"] = conditions
            if transforms:
                call_kwargs["key_transforms"] = transforms
            if callable(counted):
                # Reserve the remaining budget during the call. If the adapter
                # fails after issuing SQL, a later candidate must not reuse an
                # unknown number of statements. A budget-exhaustion exception
                # is the adapter's preflight signal and therefore releases it.
                statements_by_pair[pair] = used + remaining
                try:
                    metrics, statement_count = counted(
                        objects[left_key],
                        objects[right_key],
                        candidate["source_keys"],
                        candidate["target_keys"],
                        max_aggregate_queries=remaining,
                        **call_kwargs,
                    )
                except AggregateQueryBudgetExceeded:
                    statements_by_pair[pair] = used
                    raise
                except AggregateQueryExecutionError as exc:
                    statements_by_pair[pair] = used + min(exc.executed_count, remaining)
                    raise
                if (
                    isinstance(statement_count, bool)
                    or not isinstance(statement_count, int)
                    or statement_count <= 0
                ):
                    raise ValueError("Aggregate adapter returned invalid statement evidence")
                statements_by_pair[pair] = used + statement_count
                if statement_count > remaining:
                    base["caution"] = "aggregate_query_budget_exhausted"
                    results.append(base)
                    continue
            else:
                # Legacy adapters are contractually limited to one aggregate
                # statement per call. Charge before dispatch so an exception
                # after SQL execution cannot let a later candidate exceed the
                # pair budget.
                statements_by_pair[pair] = used + 1
                metrics = source.relationship_metrics(
                    objects[left_key],
                    objects[right_key],
                    candidate["source_keys"],
                    candidate["target_keys"],
                    **call_kwargs,
                )
        except PermissionError:
            base["caution"] = "source_permission_unavailable"
            results.append(base)
            continue
        except AggregateQueryBudgetExceeded:
            base["caution"] = "aggregate_query_budget_exhausted"
            results.append(base)
            continue
        except Exception as exc:
            base["caution"] = safe_error_label(exc)
            results.append(base)
            continue
        numeric_fields = (
            "source_match_rate",
            "target_match_rate",
            "fanout",
            "source_fanout",
            "target_fanout",
        )
        valid_metrics = (
            isinstance(metrics, dict)
            and all(
                isinstance(metrics.get(field), (int, float))
                and not isinstance(metrics.get(field), bool)
                and math.isfinite(metrics[field])
                for field in numeric_fields
            )
            and all(0 <= metrics[field] <= 1 for field in numeric_fields[:2])
            and all(metrics[field] >= 0 for field in numeric_fields[2:])
            and metrics.get("cardinality") in {"1:1", "N:1", "1:N", "N:N", "unknown"}
            and isinstance(metrics.get("normalization_collision", False), bool)
        )
        if not valid_metrics:
            base["caution"] = (
                "aggregate source returned invalid relationship metrics; validation is not trusted"
            )
            results.append(base)
            continue
        try:
            RelationshipMetricsContract.model_validate(metrics)
        except Exception:
            base["caution"] = (
                "aggregate source returned invalid typed metrics; validation is not trusted"
            )
            results.append(base)
            continue
        if conditions:
            metrics = {
                **metrics,
                "condition_scope": "filtered_rows_on_declared_sides",
                "conditions_applied": len(conditions),
            }
        base["metrics"] = metrics
        if metrics.get("normalization_collision"):
            base["verdict"] = "not_checked"
            base["served"] = False
            base["caution"] = "lossy key normalization collision detected; validation is unsafe"
            results.append(base)
            continue
        good = min(metrics["source_match_rate"], metrics["target_match_rate"]) > min_match_rate
        if not good:
            base["verdict"] = "below_threshold"
            base["caution"] = f"match below configured minimum {min_match_rate:g}"
        else:
            left_entity = (entities or {}).get(left_key, {})
            right_entity = (entities or {}).get(right_key, {})
            source_preserved = metrics.get("source_side_preserved")
            target_preserved = metrics.get("target_side_preserved")
            if not isinstance(source_preserved, bool):
                source_preserved = metrics.get("source_fanout", metrics["fanout"]) <= 1
            if not isinstance(target_preserved, bool):
                target_preserved = metrics.get("target_fanout", 1.0) <= 1
            base["measure_guidance"] = _measure_guidance(
                left_key,
                left_entity if isinstance(left_entity, dict) else {},
                candidate["source_keys"],
                side_preserved=source_preserved,
                match_rate=metrics["source_match_rate"],
            ) + _measure_guidance(
                right_key,
                right_entity if isinstance(right_entity, dict) else {},
                candidate["target_keys"],
                side_preserved=target_preserved,
                match_rate=metrics["target_match_rate"],
            )
        if good and metrics.get("source_fanout", metrics["fanout"]) > 1:
            if metrics["cardinality"] == "1:N":
                base["verdict"] = "warning_one_to_many"
            elif metrics["cardinality"] == "N:N":
                base["verdict"] = "warning_many_to_many"
            else:
                base["verdict"] = "warning_row_multiplication"
            left_entity = (entities or {}).get(left_key, {})
            right_entity = (entities or {}).get(right_key, {})
            # Verified grain and measured fanout establish join behavior, not
            # that any particular measure is additive or safe to collapse.
            # Never emit generic pre-aggregation advice until measure-specific
            # semantics and the consumer's target grain have been established.
            base["aggregate_first"] = None
            base["aggregation_safety"] = {
                "status": "not_established",
                "recommended_preaggregation": None,
                "measure_specific_safety": "not_established",
                "reason": (
                    "measured join fanout does not establish measure-specific safety "
                    "or a consumer target grain"
                ),
            }
            base["served"] = True
            cardinality = metrics["cardinality"]
            if cardinality == "1:N":
                risk = "1:N join can multiply source-side rows"
            elif cardinality == "N:1":
                risk = "N:1 relationship; this join direction does not multiply source-side rows"
            elif cardinality == "N:N":
                risk = "N:N relationship can multiply rows"
            elif cardinality == "1:1":
                risk = "1:1 relationship with directional fanout reported above one"
            else:
                risk = "join direction has measured row multiplication"
            base["caution"] = risk + "; measure-specific pre-aggregation safety is not established"
        elif good:
            base["verdict"] = "accepted"
            base["served"] = True
            if metrics.get("target_fanout", 1.0) > 1:
                base["aggregation_safety"] = {
                    "status": "not_established",
                    "recommended_preaggregation": None,
                    "measure_specific_safety": "not_established",
                    "reason": (
                        "target-side rows repeat in this direction; metric and target grain "
                        "were not specified"
                    ),
                }
                base["caution"] = (
                    "source rows are preserved in this direction; target-side measures may be "
                    "multiplied when joining back toward the source"
                )
        if candidate.get("type") == "temporal":
            temporal_caution = "temporal association is not evidence of causation"
            base["caution"] = "; ".join(
                part for part in (base["caution"], temporal_caution) if part
            )
        results.append(base)
    return results
