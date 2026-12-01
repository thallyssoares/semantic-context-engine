"""Independent semantic and relationship processing stages for sync."""

import json
from typing import Any

from semantic_context_engine.sources.base import Source
from semantic_context_engine.enrichment import StructuredLLM
from semantic_context_engine.registry import Registry
from semantic_context_engine.errors import (
    AggregateQueryBudgetExceeded,
    AggregateQueryExecutionError,
    safe_error_label,
)


class SemanticPipeline:
    """Preserve, enrich, and invalidate semantic artifacts for a candidate."""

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
        enrich: bool,
        relations: bool,
        recompute_relations: bool,
        publish: bool,
        recompile: bool = False,
    ):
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
            for key in enrichment_keys:
                try:
                    entity = enrich_object(
                        self.source,
                        candidate.objects[key],
                        self.llm,
                        query_budget=self.config.enrichment_query_budget,
                        hierarchy_query_budget=getattr(self.config, "hierarchy_query_budget", 0),
                        formula_query_budget=getattr(self.config, "formula_query_budget", 4),
                        discriminator_query_budget=getattr(
                            self.config, "discriminator_query_budget", 0
                        ),
                    ).to_dict()
                    entities[key] = entity
                    enriched_keys.append(key)
                    grain_checks[key] = entity["grain_check"]
                except Exception as exc:
                    # Provider output and validation errors may contain model
                    # text or source values. Reports expose only stable labels.
                    enrichment_failed[key] = safe_error_label(exc)
            if enrichment_failed:
                report["status"] = "failed"
                report["enrichment_failed"] = enrichment_failed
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
                validate_candidates,
            )
            import hashlib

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
            if self.llm is not None and affected_pairs:
                try:
                    affected_objects = {
                        key: obj
                        for key, obj in snapshots_objects.items()
                        if any(key in pair_members(token) for token in run_pair_tokens)
                    }
                    from semantic_context_engine.enrichment import _generate

                    generated = _generate(
                        self.llm,
                        "relations",
                        {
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
            semantic_data["schema_version"] = 2
            if run_pair_tokens:
                semantic_data["relation_pair_cursor"] = run_pair_tokens[-1]
            report["relations"] = {**relation_summary, "items": relation_results}

        return {"semantic_data": semantic_data, "report": report}
