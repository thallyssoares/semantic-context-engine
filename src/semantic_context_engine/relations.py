"""Build-time relationship candidates and evidence-based validation."""

from __future__ import annotations

import re
import math
from typing import AbstractSet
from semantic_context_engine.sources.base import (
    RelationshipAggregateSource,
    SourceCapabilities,
)
from semantic_context_engine.domain_contracts import RelationshipMetricsContract
from semantic_context_engine.errors import UnsupportedCapabilityError, safe_error_label


def _norm(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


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
            "conditions": [],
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
        if not isinstance(source, RelationshipAggregateSource):
            base["caution"] = safe_error_label(UnsupportedCapabilityError())
            results.append(base)
            continue
        try:
            metrics = source.relationship_metrics(
                objects[left_key],
                objects[right_key],
                candidate["source_keys"],
                candidate["target_keys"],
            )
        except PermissionError:
            base["caution"] = "source_permission_unavailable"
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
        elif metrics.get("source_fanout", metrics["fanout"]) > 1:
            if metrics["cardinality"] == "1:N":
                base["verdict"] = "warning_one_to_many"
            elif metrics["cardinality"] == "N:N":
                base["verdict"] = "warning_many_to_many"
            else:
                base["verdict"] = "warning_row_multiplication"
            left_entity = (entities or {}).get(left_key, {})
            right_entity = (entities or {}).get(right_key, {})
            left_check = left_entity.get("grain_check", {}).get("status")
            right_check = right_entity.get("grain_check", {}).get("status")
            left_grain = (
                set(left_entity.get("grain", []))
                if left_check in {"verified", "corrected"}
                else set()
            )
            right_grain = (
                set(right_entity.get("grain", []))
                if right_check in {"verified", "corrected"}
                else set()
            )
            left_extra = left_grain - set(candidate["source_keys"])
            right_extra = right_grain - set(candidate["target_keys"])
            if left_extra and not right_extra:
                base["aggregate_first"] = left_key
            elif right_extra and not left_extra:
                base["aggregate_first"] = right_key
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
            base["caution"] = (
                risk + "; aggregate_first is based on verified entity grain where available"
            )
        else:
            base["verdict"] = "accepted"
            base["served"] = True
            if metrics.get("target_fanout", 1.0) > 1:
                base["caution"] = (
                    "source rows are preserved in this direction; target-side measures may be "
                    "multiplied when joining back toward the source"
                )
        results.append(base)
    return results
