"""Independent semantic and relationship processing stages for sync."""

import json
import hashlib
import re
import math
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from semantic_context_engine.sources.base import Source
from semantic_context_engine.enrichment import StructuredLLM
from semantic_context_engine.registry import Registry
from semantic_context_engine.errors import (
    AggregateQueryBudgetExceeded,
    AggregateQueryExecutionError,
    ProviderDiagnosticError,
    ProviderError,
    SemanticValidationError,
    SourceError,
    StorageError,
    safe_error_label,
)


_ENRICHMENT_STAGES = ("taxonomy", "families", "synthesis", "grain_correction")


def _safe_identity(value: Any) -> str:
    if (
        type(value) is str
        and 0 < len(value) <= 128
        and re.fullmatch(r"[A-Za-z0-9_.:/+-]+", value)
        and not re.search(
            r"(?i)(secret|token|api[_-]?key|bearer|credential|password|private[_-]?key|authorization)",
            value,
        )
        and not re.fullmatch(r"[A-Za-z0-9_-]{32,}", value)
    ):
        return value
    return "unknown"


def _safe_count(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class _ObservedStructuredLLM:
    """Count adapter calls and bounded telemetry without retaining inputs/outputs."""

    def __init__(self, adapter: StructuredLLM) -> None:
        self._adapter = adapter
        self.invocations = 0
        self.stage_calls: dict[str, int] = {}
        self.stage_durations: dict[str, float] = {}
        self.last_stage = "unknown_stage"
        self._retry_start = _safe_count(getattr(adapter, "retry_count", None))
        usage = getattr(adapter, "usage_totals", None)
        self._usage_start: dict[str, int] = {}
        if isinstance(usage, dict):
            for key, item in usage.items():
                value = _safe_count(item)
                if type(key) is str and value is not None:
                    self._usage_start[key] = value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    def record_retry(self) -> None:
        value = _safe_count(getattr(self._adapter, "retry_count", None))
        if value is not None:
            try:
                setattr(self._adapter, "retry_count", value + 1)
            except (AttributeError, TypeError):
                pass

    def generate(self, stage, context, schema, *, timeout_seconds):
        self.invocations += 1
        self.last_stage = stage if stage in _ENRICHMENT_STAGES else "unknown_stage"
        self.stage_calls[self.last_stage] = self.stage_calls.get(self.last_stage, 0) + 1
        started = time.perf_counter()
        try:
            return self._adapter.generate(stage, context, schema, timeout_seconds=timeout_seconds)
        finally:
            elapsed = max(0.0, time.perf_counter() - started)
            self.stage_durations[self.last_stage] = (
                self.stage_durations.get(self.last_stage, 0.0) + elapsed
            )

    def telemetry(self) -> dict[str, Any]:
        retry_end = _safe_count(getattr(self._adapter, "retry_count", None))
        retry_delta: int | str = (
            max(0, retry_end - self._retry_start)
            if retry_end is not None and self._retry_start is not None
            else "unknown"
        )
        usage = getattr(self._adapter, "usage_totals", None)
        tokens: dict[str, int] | str = "unknown"
        if isinstance(usage, dict):
            tokens = {}
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                value = _safe_count(usage.get(key))
                if value is not None:
                    tokens[key] = max(0, value - self._usage_start.get(key, 0))
            if not tokens:
                tokens = "unknown"
        if hasattr(self._adapter, "configured_provider_name"):
            configured_provider = getattr(self._adapter, "configured_provider_name")
        else:
            configured_provider = getattr(self._adapter, "provider_name", None)
        if hasattr(self._adapter, "configured_model_name"):
            configured_model = getattr(self._adapter, "configured_model_name")
        else:
            configured_model = getattr(self._adapter, "model_name", None)
        observed_provider = getattr(self._adapter, "observed_provider_name", None)
        observed_model = getattr(self._adapter, "observed_model_name", None)
        finish_reason = getattr(self._adapter, "last_finish_reason", None)
        if finish_reason not in {"stop", "length", "tool_calls", "content_filter", "error"}:
            finish_reason = "unknown"
        return {
            "adapter_identity": _safe_identity(type(self._adapter).__name__) or "unknown",
            "configured_provider_identity": _safe_identity(configured_provider),
            "configured_model_identity": _safe_identity(configured_model),
            "observed_provider_identity": _safe_identity(observed_provider),
            "observed_model_identity": _safe_identity(observed_model),
            "adapter_invocation_count": self.invocations,
            "stage_call_counts": dict(self.stage_calls),
            "stage_duration_seconds": {
                stage: round(seconds, 6) for stage, seconds in self.stage_durations.items()
            },
            "retry_count": retry_delta,
            "token_usage": tokens,
            "finish_reason": finish_reason,
            "http_request_count": "unknown",
        }


def _enrichment_diagnostic(
    object_key: str, exc: BaseException, llm: _ObservedStructuredLLM
) -> dict[str, Any]:
    if isinstance(exc, SemanticValidationError):
        result = exc.to_diagnostic(object_key)
    elif isinstance(exc, ProviderDiagnosticError):
        result = exc.to_diagnostic(object_key)
    elif isinstance(exc, SourceError):
        result = {
            "object": object_key,
            "stage": llm.last_stage,
            "category": "source_failure",
            "code": "source_unavailable",
            "retryable": False,
        }
    elif isinstance(exc, StorageError):
        result = {
            "object": object_key,
            "stage": llm.last_stage,
            "category": "storage_failure",
            "code": "storage_unavailable",
            "retryable": False,
        }
    elif isinstance(exc, ProviderError):
        result = {
            "object": object_key,
            "stage": llm.last_stage,
            "category": "transport_failure",
            "code": "provider_invocation_failed",
            "retryable": False,
        }
    else:
        result = {
            "object": object_key,
            "stage": llm.last_stage,
            "category": "internal_error",
            "code": "unexpected_error",
            "retryable": False,
        }
    result["telemetry"] = llm.telemetry()
    return result


def _sanitize_sample_context(
    object_key: str,
    values: Any,
    transform,
    *,
    allowed_columns: list[str],
    max_payload_bytes: int,
    max_value_bytes: int,
) -> Any:
    if not isinstance(values, (dict, list)):
        raise ValueError("Sampling returned malformed bounded values")

    def safe_value(column: str, value: Any) -> Any:
        if transform is not None:
            value = transform(object_key, column, value)
        if value is None or isinstance(value, bool):
            if len(json.dumps(value).encode("utf-8")) > max_value_bytes:
                raise ValueError("Sample value exceeds configured byte budget")
            return value
        if isinstance(value, int):
            if len(str(value).encode("utf-8")) > max_value_bytes:
                raise ValueError("Sample value exceeds configured byte budget")
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("Sample numeric value is not finite")
            if len(str(value).encode("utf-8")) > max_value_bytes:
                raise ValueError("Sample value exceeds configured byte budget")
            return value
        if isinstance(value, (date, datetime)):
            value = value.isoformat()
        elif isinstance(value, Decimal):
            value = str(value)
        if not isinstance(value, str):
            raise ValueError("Sample transform must return JSON scalar values")
        raw = value.encode("utf-8")
        if len(raw) > max_value_bytes:
            raise ValueError("Sample value exceeds configured byte budget")
        return value

    safe: Any
    if isinstance(values, list):
        safe = [
            {str(column): safe_value(str(column), value) for column, value in row.items()}
            for row in values
            if isinstance(row, dict)
        ]
    else:
        safe = {
            str(column): [safe_value(str(column), item) for item in items]
            for column, items in values.items()
            if isinstance(items, list)
        }
    returned_columns = (
        {name for row in safe for name in row} if isinstance(safe, list) else set(safe)
    )
    if not returned_columns <= set(allowed_columns):
        raise ValueError("Sampling source returned a non-allowlisted column")
    size = len(json.dumps(safe, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if size > max_payload_bytes:
        raise ValueError("Sample payload exceeds configured byte budget")
    return safe


def _contains_sample_value(entity: Any, sample: Any) -> bool:
    candidates: list[Any] = []

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, str) and value:
            candidates.append(value)
        elif isinstance(value, (bool, int, float)):
            candidates.append(str(value))

    collect(sample)
    serialized: list[str] = []

    def scan(value: Any) -> None:
        if isinstance(value, dict):
            for item in value.values():
                scan(item)
        elif isinstance(value, list):
            for item in value:
                scan(item)
        elif isinstance(value, str):
            serialized.append(value)
        elif value is not None:
            serialized.append(str(value))

    scan(entity)
    for candidate in candidates:
        if candidate in (None, ""):
            continue
        if any(value == candidate for value in serialized):
            return True
        if isinstance(candidate, str):
            if len(candidate) >= 4 and any(candidate in value for value in serialized):
                return True
            if len(candidate) < 4:
                token = re.compile(r"(?<![\w])" + re.escape(candidate) + r"(?![\w])")
                if any(token.search(value) for value in serialized):
                    return True
    return False


def _relationship_semantic_projection(
    semantic_data: dict | None,
    object_keys: set[str],
    candidates: list[dict],
    object_overrides: dict,
    *,
    max_bytes: int = 131072,
    max_columns_per_object: int = 64,
) -> dict[str, Any]:
    entities = (semantic_data or {}).get("entities", {})
    needed: dict[str, set[str]] = {key: set() for key in object_keys}
    for candidate in candidates:
        for side in ("source", "target"):
            key = candidate.get(side)
            if key not in needed:
                continue
            needed[key].update(candidate.get(f"{side}_keys", []))
    projection: dict[str, Any] = {}
    for key in sorted(object_keys):
        entity = entities.get(key)
        if not isinstance(entity, dict):
            projection[key] = {"status": "semantic_unavailable"}
            continue
        columns = entity.get("columns", [])
        if not isinstance(columns, list):
            projection[key] = {"status": "semantic_unavailable"}
            continue
        by_name = {
            name: item
            for item in columns
            if isinstance(item, dict) and isinstance((name := item.get("name")), str)
        }
        essential = set(needed[key]) | set(entity.get("grain", []))
        for column in columns:
            if not isinstance(column, dict):
                continue
            if column.get("role") in {"additive_measure", "non_additive_measure"}:
                name = column.get("name")
                if isinstance(name, str):
                    essential.add(name)
                essential.update(
                    item for item in column.get("recompute_from", []) if isinstance(item, str)
                )
        if entity.get("time_column"):
            essential.add(entity["time_column"])
        for path in entity.get("hierarchies", []):
            if isinstance(path, list):
                essential.update(item for item in path if isinstance(item, str))
        essential_order = sorted(essential)
        if len(essential_order) > max_columns_per_object:
            raise ValueError("Relationship semantic context exceeds essential column limit")
        selected = essential_order + [
            name
            for name in sorted(by_name)
            if name not in essential and len(essential_order) < max_columns_per_object
        ]
        selected = selected[:max_columns_per_object]
        overrides = object_overrides.get(key, {})
        relevant_override = {
            field: overrides[field]
            for field in ("role", "family", "description", "time_column", "grain", "limitations")
            if field in overrides
        }
        override_columns = overrides.get("columns", {})
        if isinstance(override_columns, dict):
            relevant_override["columns"] = {
                name: override_columns[name] for name in selected if name in override_columns
            }
        projected_columns = []
        for name in selected:
            if name not in by_name:
                continue
            item = dict(by_name[name])
            column_override = (
                override_columns.get(name, {}) if isinstance(override_columns, dict) else {}
            )
            if isinstance(column_override, dict):
                item.update(column_override)
            projected_columns.append(item)
        projection[key] = {
            "description": entity.get("description", ""),
            "purpose": entity.get("purpose", entity.get("description", "")),
            "families": entity.get("families", {}),
            "grain": {
                "proposed": entity.get("grain", []),
                "verification": entity.get("grain_check", {}).get("status", "unknown"),
                "verified": entity.get("grain_check", {}).get("final")
                if entity.get("grain_check", {}).get("status") == "verified"
                else None,
            },
            "time_column": entity.get("time_column"),
            "columns": projected_columns,
            "hierarchies": [
                {"path": path, "status": "verified"} for path in entity.get("hierarchies", [])
            ],
            "hierarchy_evidence": entity.get("hierarchy_evidence", [])[:32],
            "discriminator_grain_evidence": entity.get("discriminator_grain_evidence", [])[:32],
            "formula_coverage": entity.get("formula_coverage", [])[:32],
            "limitations": entity.get("limitations", [])[:32],
            "effective_human_overrides": relevant_override,
            "omitted_column_count": max(0, len(by_name) - len(selected)),
        }
    encoded = json.dumps(projection, sort_keys=True, ensure_ascii=False, default=str).encode()
    if len(encoded) > max_bytes:
        raise ValueError("Relationship semantic context exceeds payload budget")
    return projection


class SemanticPipeline:
    """Preserve, enrich, and invalidate semantic artifacts for a candidate."""

    def __init__(
        self,
        *,
        config: Any,
        source: Source,
        llm: StructuredLLM | None,
        sample_transform=None,
    ):
        self.config = config
        self.source = source
        self.llm = llm
        self.sample_transform = sample_transform

    def process(
        self,
        registry: Registry,
        baseline,
        candidate,
        report: dict,
        snapshots_objects: dict,
        enrich: bool,
        relations: bool,
        recompute_relations: bool,
        publish: bool,
        recompile: bool = False,
        fail_fast: bool = False,
    ):
        if not isinstance(fail_fast, bool):
            raise ValueError("fail_fast must be a boolean")
        semantic_data = None
        enrichment_report = None
        if not enrich:
            try:
                prior_semantic = registry.load_semantic(baseline.version) if baseline else {}
                if prior_semantic or (baseline and report.get("status") != "no_changes"):
                    changed_keys = (
                        set(report.get("added", []))
                        | set(report.get("changed", {}))
                        | set(report.get("removed", []))
                    )
                    live_keys = set(candidate.objects)
                    entities = {
                        k: v
                        for k, v in prior_semantic.get("entities", {}).items()
                        if k in live_keys and k not in changed_keys
                    }
                    relationships = []
                    for rel in prior_semantic.get("relationships", []):
                        pair = (
                            {rel.get("source"), rel.get("target")}
                            if isinstance(rel, dict)
                            else set()
                        )
                        if pair & changed_keys:
                            stale = dict(rel)
                            stale.update(
                                {
                                    "verdict": "not_checked",
                                    "served": False,
                                    "metrics": {},
                                    "caution": "underlying structure changed; relationship validation is pending",
                                }
                            )
                            relationships.append(stale)
                        else:
                            relationships.append(rel)
                    cache = {}
                    for token, value in prior_semantic.get("relationship_cache", {}).items():
                        try:
                            pair = set(json.loads(token))
                        except Exception as exc:
                            raise ValueError(f"Corrupt relationship cache token: {exc}") from exc
                        if not pair & changed_keys and pair <= live_keys:
                            cache[token] = value
                    semantic_data = {
                        **prior_semantic,
                        "schema_version": prior_semantic.get("schema_version", 1),
                        "entities": entities,
                        "relationships": relationships,
                        "relationship_cache": cache,
                    }
                    pending = set(prior_semantic.get("semantic_pending", [])) & live_keys
                    pending.update(
                        (set(report.get("added", [])) | set(report.get("changed", {}))) & live_keys
                    )
                    pending_list = sorted(pending)
                    if pending_list or "semantic_pending" in prior_semantic:
                        semantic_data["semantic_pending"] = pending_list
            except Exception:
                report["status"] = "failed"
                report["enrichment_failed"] = {
                    "semantic": "Could not preserve baseline semantic artifact (storage_unavailable)"
                }
                return {"early_report": report}
        if enrich:
            if self.llm is None:
                report["status"] = "failed"
                report["enrichment_failed"] = {
                    "llm": "StructuredLLM must be injected when enrich=True"
                }
                return {"early_report": report}
            try:
                previous = registry.load_semantic(baseline.version) if baseline else {}
            except Exception:
                report["status"] = "failed"
                report["enrichment_failed"] = {
                    "semantic": "Could not read baseline semantic artifact (storage_unavailable)"
                }
                return {"early_report": report}
            entities = dict(previous.get("entities", {}))
            for removed_key in report.get("removed", []):
                entities.pop(removed_key, None)
            if recompile:
                # This is deliberately explicit: prompt/model changes do not
                # trigger provider work on ordinary unchanged syncs.
                enrichment_keys = sorted(candidate.objects)
            else:
                enrichment_keys = list(report.get("added", [])) + list(
                    report.get("changed", {}).keys()
                )
                # A prior structural-only publish can be enriched later without
                # pretending that its structure changed.
                enrichment_keys.extend(
                    key
                    for key in candidate.objects
                    if key not in entities and key not in enrichment_keys
                )
            from semantic_context_engine.enrichment import enrich_object

            enriched_keys = []
            grain_checks = {}
            enrichment_failed = {}
            enrichment_diagnostics: list[dict[str, Any]] = []
            stage_events: list[dict[str, str]] = []
            sampling_report: dict[str, dict[str, Any]] = {}
            sampling_queries = 0
            profile_report: dict[str, dict[str, Any]] = {}
            profile_queries = 0
            sample_policy = getattr(self.config, "sampling", {})
            sampling_enabled = bool(sample_policy.get("enabled", False))
            allowed_samples = sample_policy.get("allowed_columns", {})
            sample_mode = sample_policy.get("mode", "rows")
            sample_policy_revision = hashlib.sha256(
                json.dumps(sample_policy, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            profile_policy = getattr(self.config, "profiling", {})
            profile_enabled = bool(profile_policy.get("enabled", False))
            profile_columns = profile_policy.get("allowed_columns", {})
            profile_budget = int(profile_policy.get("max_queries_per_run", 0))
            profile_policy_revision = hashlib.sha256(
                json.dumps(profile_policy, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            for object_index, key in enumerate(enrichment_keys):
                observed_llm = _ObservedStructuredLLM(self.llm)

                def record_stage(stage: str, status: str, *, _object_key=key) -> None:
                    if stage in _ENRICHMENT_STAGES and status == "completed":
                        stage_events.append(
                            {"object": _object_key, "stage": stage, "status": "completed"}
                        )

                try:
                    sample_context = None
                    profile_context = None
                    if profile_enabled:
                        allowed_profile_columns = profile_columns.get(key, [])
                        if not allowed_profile_columns:
                            profile_report[key] = {"status": "no_approved_columns", "queries": 0}
                        elif profile_queries >= profile_budget:
                            profile_report[key] = {"status": "budget_exhausted", "queries": 0}
                        elif not getattr(
                            getattr(self.source, "capabilities", None), "column_statistics", False
                        ) or not callable(getattr(self.source, "profile_column_statistics", None)):
                            profile_report[key] = {"status": "unsupported", "queries": 0}
                        else:
                            profile_method = getattr(self.source, "profile_column_statistics")
                            measured = profile_method(
                                candidate.objects[key], allowed_profile_columns
                            )
                            actual = measured.get("query_count", 0)
                            if actual != 1 or profile_queries + actual > profile_budget:
                                raise ValueError(
                                    "Profile source exceeded its declared query budget"
                                )
                            profile_queries += actual
                            profile_context = measured.get("statistics")
                            if not isinstance(profile_context, dict):
                                raise ValueError("Profile source returned malformed statistics")
                            profile_report[key] = {"status": "measured", "queries": actual}
                    if sampling_enabled:
                        allowed_columns = allowed_samples.get(key, [])
                        budget = int(sample_policy.get("max_queries_per_run", 0))
                        cost = 1 if sample_mode == "rows" else len(allowed_columns)
                        if not allowed_columns:
                            sampling_report[key] = {"status": "no_approved_columns", "queries": 0}
                        elif sampling_queries + cost > budget:
                            sampling_report[key] = {"status": "budget_exhausted", "queries": 0}
                        elif not getattr(
                            getattr(self.source, "capabilities", None), "bounded_sampling", False
                        ) or not callable(getattr(self.source, "sample_values", None)):
                            sampling_report[key] = {"status": "unsupported", "queries": 0}
                        else:
                            sample_method = getattr(self.source, "sample_values")
                            sampled = sample_method(
                                candidate.objects[key],
                                allowed_columns,
                                mode=sample_mode,
                                max_rows=int(sample_policy.get("max_rows_per_object", 5)),
                                max_values=int(sample_policy.get("max_values_per_column", 5)),
                                max_queries=budget - sampling_queries,
                            )
                            actual_queries = sampled.get("query_count", 0)
                            if (
                                isinstance(actual_queries, bool)
                                or not isinstance(actual_queries, int)
                                or actual_queries < 0
                                or actual_queries > budget - sampling_queries
                            ):
                                raise ValueError(
                                    "Sampling source exceeded its declared query budget"
                                )
                            sampling_queries += actual_queries
                            sample_context = _sanitize_sample_context(
                                key,
                                sampled.get("values"),
                                self.sample_transform,
                                allowed_columns=allowed_columns,
                                max_payload_bytes=int(sample_policy.get("max_payload_bytes", 8192)),
                                max_value_bytes=int(sample_policy.get("max_value_bytes", 256)),
                            )
                            sampling_report[key] = {
                                "status": "sampled",
                                "queries": actual_queries,
                                "payload_bytes": len(
                                    json.dumps(sample_context, ensure_ascii=False).encode("utf-8")
                                ),
                            }
                    entity = enrich_object(
                        self.source,
                        candidate.objects[key],
                        observed_llm,
                        query_budget=self.config.enrichment_query_budget,
                        hierarchy_query_budget=getattr(self.config, "hierarchy_query_budget", 0),
                        formula_query_budget=getattr(self.config, "formula_query_budget", 4),
                        discriminator_query_budget=getattr(
                            self.config, "discriminator_query_budget", 0
                        ),
                        sample_context=sample_context,
                        profile_context=profile_context,
                        profiling_policy_revision=(
                            profile_policy_revision if profile_enabled else None
                        ),
                        sampling_policy_revision=(
                            sample_policy_revision if sampling_enabled else None
                        ),
                        stage_event_callback=record_stage,
                    ).to_dict()
                    if sample_context and _contains_sample_value(entity, sample_context):
                        raise SemanticValidationError(
                            "persistence", "sample_persistence_violation", invalid_count=1
                        )
                    entities[key] = entity
                    enriched_keys.append(key)
                    grain_checks[key] = entity["grain_check"]
                except Exception as exc:
                    # Provider output and validation errors may contain model
                    # text or source values. Reports expose only stable labels.
                    enrichment_failed[key] = safe_error_label(exc)
                    diagnostic = _enrichment_diagnostic(key, exc, observed_llm)
                    enrichment_diagnostics.append(diagnostic)
                    failed_stage = diagnostic["stage"]
                    stage_events.append({"object": key, "stage": failed_stage, "status": "failed"})
                    if fail_fast:
                        completed_for_object = {
                            event["stage"]
                            for event in stage_events
                            if event["object"] == key and event["status"] == "completed"
                        }
                        remaining_stages: tuple[str, ...] = _ENRICHMENT_STAGES
                        if failed_stage in _ENRICHMENT_STAGES:
                            remaining_stages = _ENRICHMENT_STAGES[
                                _ENRICHMENT_STAGES.index(failed_stage) + 1 :
                            ]
                        for stage in remaining_stages:
                            if stage not in completed_for_object:
                                stage_events.append(
                                    {
                                        "object": key,
                                        "stage": stage,
                                        "status": "skipped",
                                        "reason": "fail_fast",
                                    }
                                )
                        for remaining_key in enrichment_keys[object_index + 1 :]:
                            for stage in _ENRICHMENT_STAGES:
                                stage_events.append(
                                    {
                                        "object": remaining_key,
                                        "stage": stage,
                                        "status": "unattempted",
                                        "reason": "fail_fast",
                                    }
                                )
                        if relations:
                            stage_events.append(
                                {
                                    "object": "__relationships__",
                                    "stage": "relations",
                                    "status": "skipped",
                                    "reason": "enrichment_failure",
                                }
                            )
                        if publish:
                            stage_events.append(
                                {
                                    "object": "__catalog__",
                                    "stage": "publication",
                                    "status": "skipped",
                                    "reason": "enrichment_failure",
                                }
                            )
                        report["status"] = "failed"
                        report["enrichment_failed"] = enrichment_failed
                        report["enrichment_diagnostics"] = enrichment_diagnostics[:1000]
                        report["semantic_execution"] = {
                            "fail_fast": True,
                            "stages": stage_events,
                        }
                        return {"early_report": report}
            if enrichment_failed:
                report["status"] = "failed"
                report["enrichment_failed"] = enrichment_failed
                report["enrichment_diagnostics"] = enrichment_diagnostics[:1000]
                if relations:
                    stage_events.append(
                        {
                            "object": "__relationships__",
                            "stage": "relations",
                            "status": "skipped",
                            "reason": "enrichment_failure",
                        }
                    )
                if publish:
                    stage_events.append(
                        {
                            "object": "__catalog__",
                            "stage": "publication",
                            "status": "skipped",
                            "reason": "enrichment_failure",
                        }
                    )
                report["semantic_execution"] = {
                    "fail_fast": False,
                    "stages": stage_events,
                }
                return {"early_report": report}
            semantic_data = {
                **previous,
                "schema_version": previous.get("schema_version", 1),
                "entities": entities,
            }
            if "semantic_pending" in previous:
                semantic_data["semantic_pending"] = []
            enrichment_report = {
                "status": "complete",
                "enriched": enriched_keys,
                "grain_checks": grain_checks,
                "recompiled": recompile,
                "sampling": sampling_report,
                "sampling_queries": sampling_queries,
                "profiling": profile_report,
                "profiling_queries": profile_queries,
            }
            if enriched_keys and report.get("status") == "no_changes":
                report["status"] = "published" if publish else "dry_run"

        # If relationship validation is skipped, retain its records for audit
        # while invalidating evidence affected by structural change. A later
        # relations-enabled run can identify these pairs as pending and retry.
        if semantic_data is not None and not (relations or recompute_relations):
            changed_for_relations = (
                set(report.get("added", []))
                | set(report.get("changed", {}))
                | set(report.get("removed", []))
            )
            if changed_for_relations:
                for rel in semantic_data.get("relationships", []):
                    if (
                        isinstance(rel, dict)
                        and {rel.get("source"), rel.get("target")} & changed_for_relations
                    ):
                        rel.update(
                            {
                                "verdict": "not_checked",
                                "served": False,
                                "metrics": {},
                                "caution": "underlying structure changed; relationship validation is pending",
                            }
                        )
                semantic_data["relationship_cache"] = {
                    token: value
                    for token, value in semantic_data.get("relationship_cache", {}).items()
                    if not (set(json.loads(token)) & changed_for_relations)
                }

        return {
            "semantic_data": semantic_data,
            "enrichment_report": enrichment_report,
            "report": report,
        }


class RelationPipeline:
    """Generate, validate, cache, budget, and report relationship candidates."""

    def __init__(self, *, config: Any, source: Source, llm: StructuredLLM | None):
        self.config = config
        self.source = source
        self.llm = llm

    def process(
        self,
        registry: Registry,
        baseline,
        candidate,
        report: dict,
        snapshots_objects: dict,
        semantic_data: dict | None,
        relations: bool,
        recompute_relations: bool,
    ):
        if relations or recompute_relations:
            from semantic_context_engine.relations import (
                candidate_identity,
                deterministic_candidates,
                measure_guidance_signature,
                refreshed_measure_guidance,
                suppress_unverified_preaggregation_advice,
                validate_candidates,
            )
            from semantic_context_engine.enrichment import _prompt_bundle_hash, _safe_identity
            import hashlib

            def llm_provenance_snapshot():
                usage = getattr(self.llm, "usage_totals", {})
                stages = getattr(self.llm, "stage_calls", {})
                fake_calls = getattr(self.llm, "calls", None)
                return {
                    "calls": getattr(self.llm, "request_count", None),
                    "retries": getattr(self.llm, "retry_count", None),
                    "duration": getattr(self.llm, "total_duration_seconds", None),
                    "usage": dict(usage) if isinstance(usage, dict) else {},
                    "stages": dict(stages) if isinstance(stages, dict) else {},
                    "fake_calls": len(fake_calls) if isinstance(fake_calls, list) else None,
                }

            llm_start = llm_provenance_snapshot()

            def pair_key(left, right):
                return json.dumps(sorted((left, right)), separators=(",", ":"), ensure_ascii=False)

            def pair_members(token):
                return json.loads(token)

            def pair_of(item):
                left, right = item.get("source"), item.get("target")
                return (
                    pair_key(left, right)
                    if isinstance(left, str) and isinstance(right, str)
                    else None
                )

            overrides = []
            object_overrides = {}
            try:
                override_document = registry.load_overrides()
                overrides = override_document.get("relationships", [])
                object_overrides = {
                    **override_document.get("objects", {}),
                    **override_document.get("entities", {}),
                }
            except Exception as exc:
                report["status"] = "failed"
                report.setdefault("failed", {})["relations"] = (
                    f"Could not load relationship overrides ({safe_error_label(exc)})"
                )
                return {"early_report": report}

            def override_signature(token):
                scoped = [rel for rel in overrides if pair_of(rel) == token]
                raw = json.dumps(scoped, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                return hashlib.sha256(raw.encode("utf-8")).hexdigest()

            forbidden = {
                frozenset((rel.get("source"), rel.get("target")))
                for rel in overrides
                if rel.get("type") == "forbidden" and rel.get("source") and rel.get("target")
            }

            prior_semantic = {}
            if baseline:
                try:
                    prior_semantic = registry.load_semantic(baseline.version)
                except Exception as exc:
                    report["status"] = "failed"
                    report.setdefault("failed", {})["relations"] = (
                        f"Could not read baseline relationships ({safe_error_label(exc)})"
                    )
                    return {"early_report": report}
            prior_relationships = prior_semantic.get("relationships", [])
            prior_cache = prior_semantic.get("relationship_cache", {})
            prior_work = prior_semantic.get("relationship_work", {})
            if not isinstance(prior_relationships, list):
                report["status"] = "failed"
                report.setdefault("failed", {})["relations"] = "Baseline relationships are corrupt"
                return {"early_report": report}
            if not isinstance(prior_cache, dict):
                prior_cache = {}
            if not isinstance(prior_work, dict):
                prior_work = {}

            candidates = deterministic_candidates(snapshots_objects)
            # Keep previous model proposals in the work set so an interrupted
            # run can resume them even when a later invocation has no provider.
            known_candidate_ids = {candidate_identity(item) for item in candidates}
            for old in prior_relationships:
                if (
                    isinstance(old, dict)
                    and old.get("origin") == "llm"
                    and isinstance(old.get("source"), str)
                    and isinstance(old.get("target"), str)
                    and old["source"] in snapshots_objects
                    and old["target"] in snapshots_objects
                ):
                    candidate = {
                        key: old[key]
                        for key in (
                            "source",
                            "target",
                            "source_keys",
                            "target_keys",
                            "type",
                            "origin",
                            "conditions",
                            "transformations",
                        )
                        if key in old
                    }
                    if candidate_identity(candidate) not in known_candidate_ids:
                        candidates.append(candidate)
                        known_candidate_ids.add(candidate_identity(candidate))

            def work_signature(item):
                pair_token = pair_of(item)
                source_obj = snapshots_objects.get(item.get("source"))
                target_obj = snapshots_objects.get(item.get("target"))
                payload = {
                    "candidate": candidate_identity(item),
                    "source_fingerprint": getattr(source_obj, "fingerprint", None),
                    "target_fingerprint": getattr(target_obj, "fingerprint", None),
                    "override_signature": override_signature(pair_token) if pair_token else None,
                    "min_match_rate": self.config.relation_min_match_rate,
                    "evidence_policy": "relationship-validation-v1",
                    "aggregate_capability": bool(
                        getattr(
                            getattr(self.source, "capabilities", None),
                            "relationship_aggregate",
                            False,
                        )
                    ),
                }
                raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                return hashlib.sha256(raw.encode("utf-8")).hexdigest()

            candidate_signatures = {
                candidate_identity(item): work_signature(item) for item in candidates
            }
            prior_result_by_id = {}
            for old in prior_relationships:
                if isinstance(old, dict):
                    old_id = old.get("candidate_id") or candidate_identity(old)
                    prior_result_by_id[old_id] = old

            candidates_per_pair: dict[str, int] = {}
            for item in candidates:
                token = pair_of(item)
                if token:
                    candidates_per_pair[token] = candidates_per_pair.get(token, 0) + 1
            legacy_reusable_ids = set()
            if not prior_work and not recompute_relations:
                for item in candidates:
                    cid = candidate_identity(item)
                    token = pair_of(item)
                    old = prior_result_by_id.get(cid)
                    if (
                        token
                        and candidates_per_pair.get(token) == 1
                        and prior_cache.get(token) == override_signature(token)
                        and isinstance(old, dict)
                        and (
                            old.get("verdict") != "not_checked"
                            or old.get("metrics")
                            or "unsupported" in old.get("caution", "")
                            or "forbidden" in old.get("caution", "")
                            or "lineage is structural evidence" in old.get("caution", "")
                        )
                    ):
                        legacy_reusable_ids.add(cid)

            prior_pairs = {pair_of(item) for item in prior_relationships if pair_of(item)}
            object_keys = set(snapshots_objects)
            import itertools

            potential_pairs = {
                pair_key(left, right)
                for left, right in itertools.combinations(sorted(object_keys), 2)
            }
            current_pairs = potential_pairs | {
                token for token in prior_pairs if set(pair_members(token)) <= object_keys
            }
            prior_semantic_signatures = prior_semantic.get("relationship_semantic_signatures", {})
            if not isinstance(prior_semantic_signatures, dict):
                prior_semantic_signatures = {}
            current_semantic_signatures: dict[str, str] = {}
            for token in current_pairs:
                pair_objects = set(pair_members(token))
                pair_candidates = [item for item in candidates if pair_of(item) == token]
                projection = _relationship_semantic_projection(
                    semantic_data, pair_objects, pair_candidates, object_overrides
                )
                payload = json.dumps(
                    projection, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
                current_semantic_signatures[token] = hashlib.sha256(
                    payload.encode("utf-8")
                ).hexdigest()
            override_pairs = {pair_of(item) for item in overrides if pair_of(item)}
            changed_objects = (
                set(report.get("added", []))
                | set(report.get("changed", {}))
                | set(report.get("removed", []))
            )

            all_pair_tokens = current_pairs | prior_pairs | override_pairs | set(prior_cache)
            if recompute_relations or (not prior_cache and not prior_work):
                affected_pairs = set(current_pairs) | (prior_pairs & current_pairs)
            else:
                affected_pairs = {
                    token
                    for token in all_pair_tokens
                    if token in current_pairs
                    and (
                        set(pair_members(token)) & changed_objects
                        or prior_cache.get(token) != override_signature(token)
                    )
                }
            affected_pairs.update(
                token
                for token, signature in current_semantic_signatures.items()
                if prior_semantic_signatures.get(token) != signature
            )
            # A candidate-level pending/retryable record always reopens its
            # pair; a pair digest alone cannot mark a partially processed pair
            # complete.
            for item in candidates:
                cid = candidate_identity(item)
                work = prior_work.get(cid)
                if not isinstance(work, dict) and cid in legacy_reusable_ids:
                    continue
                if not isinstance(work, dict) or work.get("signature") != candidate_signatures[cid]:
                    if pair_of(item) in current_pairs:
                        affected_pairs.add(pair_of(item))
                elif work.get("state") in {"pending", "retryable"}:
                    if pair_of(item) in current_pairs:
                        affected_pairs.add(pair_of(item))
            ordered_pairs = sorted(affected_pairs)
            cursor = prior_semantic.get("relation_pair_cursor")
            if isinstance(cursor, str) and ordered_pairs:
                ordered_pairs = [token for token in ordered_pairs if token > cursor] + [
                    token for token in ordered_pairs if token <= cursor
                ]
            run_pair_tokens = ordered_pairs[: self.config.relation_max_pairs]
            run_pair_set = set(run_pair_tokens)
            all_candidate_specs = list(candidates)
            candidates = [item for item in candidates if pair_of(item) in run_pair_set]
            llm_rejections = 0
            generated: dict[str, list[dict[str, Any]]] = {"proposals": [], "annotations": []}
            relation_llm_invoked = False
            if self.llm is not None and affected_pairs:
                try:
                    affected_objects = {
                        key: obj
                        for key, obj in snapshots_objects.items()
                        if any(key in pair_members(token) for token in run_pair_tokens)
                    }
                    from semantic_context_engine.enrichment import _generate

                    relation_llm_invoked = True
                    generated = _generate(
                        self.llm,
                        "relations",
                        {
                            "semantic_context": _relationship_semantic_projection(
                                semantic_data,
                                set(affected_objects),
                                candidates,
                                object_overrides,
                            ),
                            "objects": {
                                key: {
                                    "fqn": obj.fqn,
                                    "columns": {
                                        name: col.data_type for name, col in obj.columns.items()
                                    },
                                    "variant_keys": [
                                        {
                                            "column": item.column,
                                            "discriminator": item.discriminator,
                                            "key": item.key,
                                            "value_type": item.value_type,
                                            "status": item.status,
                                        }
                                        for item in obj.variant_keys
                                    ],
                                }
                                for key, obj in affected_objects.items()
                            },
                            "candidates": candidates,
                        },
                        {
                            "proposals": "candidate objects and existing key columns",
                            "annotations": "candidate id, answers, caution",
                        },
                    )
                    from semantic_context_engine.enrichment import RelationsOutput

                    generated = RelationsOutput.model_validate(generated).model_dump(mode="python")
                    if not isinstance(generated, dict) or set(generated) != {
                        "proposals",
                        "annotations",
                    }:
                        raise ValueError(
                            "relations output must contain exactly proposals and annotations"
                        )
                    if not isinstance(generated["proposals"], list) or not isinstance(
                        generated["annotations"], list
                    ):
                        raise ValueError("relations proposals and annotations must be lists")
                    known = {candidate_identity(item) for item in candidates}
                    for item in generated["proposals"]:
                        if (
                            not isinstance(item, dict)
                            or set(item)
                            - {
                                "source",
                                "target",
                                "source_keys",
                                "target_keys",
                                "transformations",
                                "conditions",
                            }
                            or not {"source", "target", "source_keys", "target_keys"} <= set(item)
                        ):
                            llm_rejections += 1
                            continue
                        sk, tk = item["source_keys"], item["target_keys"]
                        if (
                            item["source"] not in affected_objects
                            or item["target"] not in affected_objects
                            or pair_of(item) not in run_pair_set
                            or not isinstance(sk, list)
                            or not isinstance(tk, list)
                            or not sk
                            or len(sk) != len(tk)
                            or any(k not in snapshots_objects[item["source"]].columns for k in sk)
                            or any(k not in snapshots_objects[item["target"]].columns for k in tk)
                        ):
                            llm_rejections += 1
                            continue
                        if all(
                            "DATE" in snapshots_objects[item["source"]].columns[k].data_type.upper()
                            or "TIME"
                            in snapshots_objects[item["source"]].columns[k].data_type.upper()
                            for k in sk
                        ) and all(
                            "DATE" in snapshots_objects[item["target"]].columns[k].data_type.upper()
                            or "TIME"
                            in snapshots_objects[item["target"]].columns[k].data_type.upper()
                            for k in tk
                        ):
                            llm_rejections += 1
                            continue
                        proposal = {**item, "origin": "llm", "type": "join"}
                        signature = candidate_identity(proposal)
                        if signature not in known:
                            candidates.append(proposal)
                            all_candidate_specs.append(proposal)
                            known.add(signature)
                except Exception as exc:
                    report["status"] = "failed"
                    report.setdefault("failed", {})["relations"] = safe_error_label(exc)
                    return {"early_report": report}

            # Persist work per candidate; pair selection and pair cache are not
            # evidence that every candidate in that pair completed.
            def candidate_priority(item):
                cid = candidate_identity(item)
                old_work = prior_work.get(cid)
                if not isinstance(old_work, dict) or old_work.get("signature") != work_signature(
                    item
                ):
                    return (1, cid)
                state = old_work.get("state")
                return (
                    0 if state in {"completed", "blocked"} else 2 if state == "retryable" else 1,
                    cid,
                )

            all_candidate_specs.sort(key=candidate_priority)
            work_records: dict[str, dict[str, str]] = {}
            result_records: dict[str, dict[str, Any]] = {}
            query_counts: dict[str, int] = {}
            aggregate_queries = 0
            aggregate_query_count_unknown = False
            processed_pairs: set[str] = set()
            reused_candidate_ids: set[str] = set()
            for item in all_candidate_specs:
                cid = candidate_identity(item)
                token = pair_of(item)
                forbidden_candidate = (
                    frozenset((item.get("source"), item.get("target"))) in forbidden
                )
                signature = work_signature(item)
                previous = prior_work.get(cid)
                same_evidence = (
                    isinstance(previous, dict) and previous.get("signature") == signature
                )
                previous_state = (
                    previous.get("state")
                    if isinstance(previous, dict) and previous.get("signature") == signature
                    else None
                )
                reusable = (
                    (
                        same_evidence
                        and previous_state in {"completed", "blocked"}
                        or cid in legacy_reusable_ids
                    )
                    and not recompute_relations
                    and cid in prior_result_by_id
                )
                if reusable:
                    result = dict(prior_result_by_id[cid])
                    result["candidate_id"] = cid
                    reused_candidate_ids.add(cid)
                    latest_entities = (semantic_data or {}).get(
                        "entities", prior_semantic.get("entities", {})
                    )
                    expected_aggregation_signature = measure_guidance_signature(
                        result.get("source", ""),
                        result.get("target", ""),
                        latest_entities,
                        object_overrides,
                    )
                    result = suppress_unverified_preaggregation_advice(
                        result,
                        basis_changed=(
                            result.get("aggregation_guidance_signature")
                            != expected_aggregation_signature
                        ),
                    )
                    state = previous_state
                    if cid in legacy_reusable_ids and state is None:
                        state = (
                            "completed"
                            if result.get("verdict") != "not_checked" or result.get("metrics")
                            else "blocked"
                        )
                    assert state in {"completed", "blocked"}
                    work_records[cid] = {
                        "signature": signature,
                        "state": str(state),
                    }
                    result_records[cid] = result
                    continue

                if token not in run_pair_set:
                    state = "retryable" if previous_state == "retryable" else "pending"
                    result = {
                        **item,
                        "candidate_id": cid,
                        "verdict": "not_checked",
                        "served": False,
                        "metrics": {},
                        "caution": "affected pair not revalidated because the run budget was exhausted",
                    }
                    work_records[cid] = {"signature": signature, "state": state}
                    result_records[cid] = result
                    continue

                # A zero aggregate budget still permits deterministic no-query
                # outcomes (forbidden and lineage); join evidence stays pending.
                if (
                    self.config.relation_query_budget_per_pair < 1
                    and not forbidden_candidate
                    and item.get("type") != "lineage"
                ):
                    state = "retryable" if previous_state == "retryable" else "pending"
                    result = {
                        **item,
                        "candidate_id": cid,
                        "verdict": "not_checked",
                        "served": False,
                        "metrics": {},
                        "caution": "affected pair not revalidated because the run budget was exhausted",
                    }
                    work_records[cid] = {"signature": signature, "state": state}
                    result_records[cid] = result
                    continue

                # Rejected-forbidden and structural lineage candidates consume
                # no aggregate budget. Other work is bounded per pair and the
                # remaining candidates stay explicitly pending for the next run.
                no_query = forbidden_candidate or item.get("type") == "lineage"
                if (
                    not no_query
                    and query_counts.get(token, 0) >= self.config.relation_query_budget_per_pair
                ):
                    state = "retryable" if previous_state == "retryable" else "pending"
                    result = {
                        **item,
                        "candidate_id": cid,
                        "verdict": "not_checked",
                        "served": False,
                        "metrics": {},
                        "caution": "affected pair not revalidated because the run budget was exhausted",
                    }
                    work_records[cid] = {"signature": signature, "state": state}
                    result_records[cid] = result
                    continue

                class CountingSource:
                    def __init__(self, wrapped, remaining):
                        self.wrapped = wrapped
                        self.aggregate_queries = 0
                        self.charged_queries = 0
                        self.count_unknown = False
                        self.remaining = remaining

                    @property
                    def capabilities(self):
                        return self.wrapped.capabilities

                    def condition_is_approved(self, *args, **kwargs):
                        checker = getattr(self.wrapped, "condition_is_approved", None)
                        return bool(callable(checker) and checker(*args, **kwargs))

                    def relationship_metrics(self, *args, **kwargs):
                        counted = getattr(self.wrapped, "relationship_metrics_counted", None)
                        if callable(counted):
                            try:
                                metrics, count = counted(
                                    *args,
                                    max_aggregate_queries=self.remaining,
                                    **kwargs,
                                )
                            except AggregateQueryExecutionError as exc:
                                count = exc.executed_count
                                if count > self.remaining:
                                    self.aggregate_queries += count
                                    self.charged_queries += count
                                    raise AggregateQueryBudgetExceeded(
                                        "Source exceeded its aggregate statement budget"
                                    ) from None
                                self.aggregate_queries += count
                                self.charged_queries += count
                                raise
                            except AggregateQueryBudgetExceeded:
                                raise
                            except Exception:
                                # The source may have issued statements before
                                # failing. Keep the report truthful (unknown)
                                # and reserve the rest of the pair budget.
                                self.count_unknown = True
                                self.charged_queries += self.remaining
                                raise
                            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                                self.count_unknown = True
                                self.charged_queries += self.remaining
                                raise RuntimeError(
                                    "Source returned an invalid aggregate statement count"
                                )
                            self.aggregate_queries += count
                            self.charged_queries += count
                            if count == 0:
                                raise AggregateQueryBudgetExceeded(
                                    "Source returned no aggregate statement evidence"
                                )
                            if count > self.remaining:
                                raise AggregateQueryBudgetExceeded(
                                    "Source exceeded its aggregate statement budget"
                                )
                            return metrics
                        # The original extension contract is one aggregate SQL
                        # statement per relationship_metrics call. Multi-query
                        # adapters must implement relationship_metrics_counted.
                        self.aggregate_queries += 1
                        self.charged_queries += 1
                        return self.wrapped.relationship_metrics(*args, **kwargs)

                remaining_query_budget = (
                    self.config.relation_query_budget_per_pair - query_counts.get(token, 0)
                )
                counting_source = CountingSource(self.source, remaining_query_budget)
                result = validate_candidates(
                    counting_source,
                    snapshots_objects,
                    [item],
                    min_match_rate=self.config.relation_min_match_rate,
                    query_budget_per_pair=1,
                    forbidden_pairs=forbidden,
                    entities=(semantic_data or {}).get("entities", {}),
                )[0]
                aggregate_queries += counting_source.aggregate_queries
                aggregate_query_count_unknown |= counting_source.count_unknown
                if counting_source.charged_queries:
                    query_counts[token] = (
                        query_counts.get(token, 0) + counting_source.charged_queries
                    )
                result["candidate_id"] = cid
                caution = result.get("caution", "")
                if forbidden_candidate:
                    state = "blocked"
                elif item.get("type") == "lineage":
                    state = "completed"
                elif result.get("verdict") != "not_checked" or result.get("metrics"):
                    state = "completed"
                elif (
                    "unsupported_capability" in caution
                    or "validation_failed" in caution
                    or "invalid" in caution
                    or "unsupported" in caution
                    or "time-only" in caution
                ):
                    state = "blocked"
                else:
                    state = "retryable"
                work_records[cid] = {"signature": signature, "state": state}
                result_records[cid] = result
                processed_pairs.add(token)

            relation_results = [result_records[cid] for cid in sorted(result_records)]
            current_entities = (semantic_data or {}).get(
                "entities", prior_semantic.get("entities", {})
            )
            for rel in relation_results:
                if not isinstance(rel, dict):
                    continue
                # Persist explicit provenance only on newly generated records.
                # Reused legacy rows may have merged deterministic and model
                # caution with no origin marker, so preserve that uncertainty.
                if rel.get("candidate_id") not in reused_candidate_ids:
                    rel.setdefault("llm_annotations_status", "not_provided")
                rel["measure_guidance"] = refreshed_measure_guidance(
                    rel,
                    current_entities,
                    object_overrides,
                    self.config.relation_min_match_rate,
                )
                rel["measure_guidance_signature"] = measure_guidance_signature(
                    rel.get("source", ""),
                    rel.get("target", ""),
                    current_entities,
                    object_overrides,
                )
                rel["aggregation_guidance_signature"] = measure_guidance_signature(
                    rel.get("source", ""),
                    rel.get("target", ""),
                    current_entities,
                    object_overrides,
                )
            if self.llm is not None and generated["annotations"]:
                by_id = {r["id"]: r for r in relation_results if r.get("id")}
                for annotation in generated["annotations"]:
                    if (
                        not isinstance(annotation, dict)
                        or set(annotation) != {"id", "answers", "caution"}
                        or annotation.get("id") not in by_id
                        or not isinstance(annotation.get("answers"), list)
                        or any(not isinstance(x, str) for x in annotation["answers"])
                        or not isinstance(annotation.get("caution"), str)
                    ):
                        llm_rejections += 1
                        continue
                    rel = by_id[annotation["id"]]
                    rel["answers"] = annotation["answers"]
                    rel["llm_annotations_status"] = "unverified"
                    if annotation["caution"]:
                        rel["caution"] = (
                            rel["caution"] + "; " if rel["caution"] else ""
                        ) + annotation["caution"]
            unfinished_pairs = {
                pair_of(item)
                for item in all_candidate_specs
                if work_records.get(candidate_identity(item), {}).get("state")
                in {"pending", "retryable"}
            }
            relation_cache = {
                token: override_signature(token)
                for token in current_pairs
                if token not in unfinished_pairs
                and (
                    token in run_pair_set or (token not in affected_pairs and token in prior_cache)
                )
            }
            evaluated_tokens = processed_pairs
            reused_pairs = {
                pair_of(prior_result_by_id[cid])
                for cid, work in work_records.items()
                if work.get("state") == "completed"
                and cid in prior_result_by_id
                and pair_of(prior_result_by_id[cid]) not in processed_pairs
            }
            relation_summary = {
                "pairs_computed": len(evaluated_tokens),
                "pairs_carried": len(reused_pairs),
                "aggregate_queries": aggregate_queries,
                "aggregate_query_count_unknown": aggregate_query_count_unknown,
                "pairs_deferred_budget": len(
                    (affected_pairs - run_pair_set) | (unfinished_pairs & run_pair_set)
                ),
                "llm_proposals_rejected": llm_rejections,
                "pairs_forbidden_skipped": sum(
                    "forbidden" in r.get("caution", "") for r in relation_results
                ),
                "accepted": sum(r.get("verdict") == "accepted" for r in relation_results),
                "warning_many_to_many": sum(
                    r.get("verdict") == "warning_many_to_many" for r in relation_results
                ),
                "warning_one_to_many": sum(
                    r.get("verdict") == "warning_one_to_many" for r in relation_results
                ),
                "warning_row_multiplication": sum(
                    r.get("verdict")
                    in {
                        "warning_many_to_many",
                        "warning_one_to_many",
                        "warning_row_multiplication",
                    }
                    for r in relation_results
                ),
                "below_threshold": sum(
                    r.get("verdict") == "below_threshold" for r in relation_results
                ),
            }
            # Keep semantic entities and add relation state to the same immutable artifact.
            if semantic_data is None:
                semantic_data = {
                    "schema_version": 1,
                    "entities": dict(prior_semantic.get("entities", {})),
                }
            semantic_data["relationships"] = relation_results
            semantic_data["relationship_cache"] = relation_cache
            semantic_data["relationship_work"] = dict(sorted(work_records.items()))
            semantic_data["relationship_semantic_signatures"] = {
                **prior_semantic_signatures,
                **current_semantic_signatures,
            }
            previous_relation_provenance = prior_semantic.get("relationship_provenance", {})
            if not isinstance(previous_relation_provenance, dict):
                previous_relation_provenance = {}
            current_stage_calls = llm_provenance_snapshot()
            provider_calls = None
            if isinstance(llm_start["calls"], int) and isinstance(
                current_stage_calls["calls"], int
            ):
                provider_calls = max(0, current_stage_calls["calls"] - llm_start["calls"])
            elif isinstance(llm_start["stages"].get("relations"), int) and isinstance(
                current_stage_calls["stages"].get("relations"), int
            ):
                provider_calls = max(
                    0,
                    current_stage_calls["stages"]["relations"] - llm_start["stages"]["relations"],
                )
            elif isinstance(llm_start["fake_calls"], int) and isinstance(
                current_stage_calls["fake_calls"], int
            ):
                provider_calls = max(0, current_stage_calls["fake_calls"] - llm_start["fake_calls"])
            if self.llm is None:
                semantic_revision = hashlib.sha256(
                    json.dumps(
                        current_semantic_signatures,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                relationship_provenance = {
                    "provider": "deterministic",
                    "model": "none",
                    "stage": "relations",
                    "provider_calls": "0",
                    "prompt_version": "none",
                    "prompt_bundle_sha256": _prompt_bundle_hash(),
                    "semantic_input_revision": semantic_revision,
                }
            elif relation_llm_invoked or provider_calls:
                provenance_payload = {
                    key: {
                        "profiling": entity.get("provenance", {}).get("profiling_policy_revision"),
                        "sampling": entity.get("provenance", {}).get("sampling_policy_revision"),
                    }
                    for key, entity in (semantic_data or {}).get("entities", {}).items()
                    if isinstance(entity, dict) and isinstance(entity.get("provenance"), dict)
                }
                usage_delta = {
                    key: max(0, value - llm_start["usage"].get(key, 0))
                    for key, value in current_stage_calls["usage"].items()
                    if isinstance(value, int)
                    and not isinstance(value, bool)
                    and isinstance(llm_start["usage"].get(key, 0), int)
                }
                stage_delta = {
                    key: max(0, value - llm_start["stages"].get(key, 0))
                    for key, value in current_stage_calls["stages"].items()
                    if isinstance(value, int)
                    and not isinstance(value, bool)
                    and isinstance(llm_start["stages"].get(key, 0), int)
                }
                semantic_revision = hashlib.sha256(
                    json.dumps(
                        current_semantic_signatures,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                relationship_provenance = {
                    "provider": _safe_identity(
                        getattr(self.llm, "provider_name", type(self.llm).__module__)
                    ),
                    "model": _safe_identity(
                        getattr(self.llm, "model_name", type(self.llm).__name__)
                    ),
                    "stage": "relations",
                    "provider_calls": str(provider_calls)
                    if provider_calls is not None
                    else "unknown",
                    "provider_retries": (
                        str(max(0, current_stage_calls["retries"] - llm_start["retries"]))
                        if isinstance(current_stage_calls["retries"], int)
                        and isinstance(llm_start["retries"], int)
                        else "unknown"
                    ),
                    "prompt_version": _safe_identity(
                        getattr(self.llm, "prompt_version", "unknown")
                    ),
                    "prompt_bundle_sha256": _prompt_bundle_hash(),
                    "semantic_input_revision": semantic_revision,
                    "policy_revisions": json.dumps(
                        provenance_payload, sort_keys=True, separators=(",", ":")
                    ),
                    "stage_calls": json.dumps(stage_delta, sort_keys=True, separators=(",", ":")),
                    "token_usage": json.dumps(usage_delta, sort_keys=True, separators=(",", ":")),
                }
                duration_delta = current_stage_calls["duration"]
                if (
                    isinstance(duration_delta, (int, float))
                    and not isinstance(duration_delta, bool)
                    and isinstance(llm_start["duration"], (int, float))
                ):
                    relationship_provenance["duration_seconds"] = (
                        f"{max(0.0, duration_delta - llm_start['duration']):.6f}"
                    )
            else:
                relationship_provenance = dict(previous_relation_provenance)
            semantic_data["relationship_provenance"] = relationship_provenance
            semantic_data["schema_version"] = 2
            if run_pair_tokens:
                semantic_data["relation_pair_cursor"] = run_pair_tokens[-1]
            report["relations"] = {**relation_summary, "items": relation_results}

        return {"semantic_data": semantic_data, "report": report}
