"""Independent semantic and relationship processing stages for sync."""

import json
from typing import Any

from semantic_context_engine.sources.base import Source
from semantic_context_engine.enrichment import StructuredLLM
from semantic_context_engine.registry import Registry
from semantic_context_engine.errors import safe_error_label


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
                        "schema_version": 1,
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
            enrichment_keys: list[str] = list(report.get("added", [])) + list(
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
            semantic_data = {**previous, "schema_version": 1, "entities": entities}
            if "semantic_pending" in previous:
                semantic_data["semantic_pending"] = []
            enrichment_report = {
                "status": "complete",
                "enriched": enriched_keys,
                "grain_checks": grain_checks,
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
                deterministic_candidates,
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
            try:
                overrides = registry.load_overrides().get("relationships", [])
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
            if not isinstance(prior_relationships, list):
                report["status"] = "failed"
                report.setdefault("failed", {})["relations"] = "Baseline relationships are corrupt"
                return {"early_report": report}
            if not isinstance(prior_cache, dict):
                prior_cache = {}

            candidates = deterministic_candidates(snapshots_objects)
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
            if recompute_relations or not prior_cache:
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
            run_pair_tokens = sorted(affected_pairs)[: self.config.relation_max_pairs]
            run_pair_set = set(run_pair_tokens)
            removed_objects = set(report.get("removed", []))
            # Unaffected pairs are carried exactly as loaded. Pairs touching
            # removed objects disappear; changed pairs must be recomputed.
            carried = [
                item
                for item in prior_relationships
                if pair_of(item) not in affected_pairs
                and not (set(pair_members(pair_of(item))) & removed_objects)
            ]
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
                    known = {
                        (
                            c["source"],
                            c["target"],
                            tuple(c["source_keys"]),
                            tuple(c["target_keys"]),
                        )
                        for c in candidates
                    }
                    for item in generated["proposals"]:
                        if not isinstance(item, dict) or set(item) != {
                            "source",
                            "target",
                            "source_keys",
                            "target_keys",
                        }:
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
                        signature = (
                            item["source"],
                            item["target"],
                            tuple(sk),
                            tuple(tk),
                        )
                        if signature not in known:
                            candidates.append({**item, "origin": "llm", "type": "join"})
                            known.add(signature)
                except Exception as exc:
                    report["status"] = "failed"
                    report.setdefault("failed", {})["relations"] = safe_error_label(exc)
                    return {"early_report": report}

            # Limits are over distinct object pairs per run and candidate
            # aggregate validations per pair. Carrying old results costs no queries.
            selected_pairs = list(run_pair_tokens)
            selected_candidates: list[dict[str, Any]] = []
            for item in candidates:
                token = pair_of(item)
                if (
                    sum(bool(pair_of(selected) == token) for selected in selected_candidates)
                    < self.config.relation_query_budget_per_pair
                ):
                    selected_candidates.append(item)
            candidates = selected_candidates
            if candidates:

                class CountingSource:
                    def __init__(self, wrapped):
                        self.wrapped = wrapped
                        self.aggregate_queries = 0

                    @property
                    def capabilities(self):
                        return self.wrapped.capabilities

                    def relationship_metrics(self, *args, **kwargs):
                        self.aggregate_queries += 1
                        return self.wrapped.relationship_metrics(*args, **kwargs)

                counting_source = CountingSource(self.source)
                recomputed = validate_candidates(
                    counting_source,
                    snapshots_objects,
                    candidates,
                    min_match_rate=self.config.relation_min_match_rate,
                    query_budget_per_pair=self.config.relation_query_budget_per_pair,
                    forbidden_pairs=forbidden,
                    entities=(semantic_data or {}).get("entities", {}),
                )
                aggregate_queries = counting_source.aggregate_queries
            else:
                recomputed = []
                aggregate_queries = 0
            if self.llm is not None and generated["annotations"]:
                by_id = {r["id"]: r for r in recomputed}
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
            uncomputed_tokens = affected_pairs - {pair_of(item) for item in recomputed}
            evaluated_tokens = {pair_of(item) for item in recomputed}
            for item in prior_relationships:
                token = pair_of(item)
                if token in uncomputed_tokens and token in current_pairs:
                    stale = dict(item)
                    stale.update(
                        {
                            "verdict": "not_checked",
                            "served": False,
                            "metrics": {},
                            "caution": "affected pair not revalidated because the run budget was exhausted",
                        }
                    )
                    recomputed.append(stale)
            relation_results = carried + recomputed
            relation_cache = {
                token: override_signature(token)
                for token in current_pairs
                if token in run_pair_set or (token not in affected_pairs and token in prior_cache)
            }
            relation_summary = {
                "pairs_computed": len(evaluated_tokens),
                "pairs_carried": len({pair_of(r) for r in carried}),
                "aggregate_queries": aggregate_queries,
                "pairs_deferred_budget": len(affected_pairs - set(selected_pairs)),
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
            report["relations"] = {**relation_summary, "items": relation_results}

        return {"semantic_data": semantic_data, "report": report}
