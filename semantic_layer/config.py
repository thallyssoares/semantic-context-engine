from __future__ import annotations

import os
import json
import re
from typing import Dict, List, Optional, Set, Tuple

from semantic_layer.normalization import normalize_object_metadata
from semantic_layer.sources.fake import FakeSource
from semantic_layer.registry import LocalStorage, Registry


class SemanticConfig:
    """Modelo de configuração da semantic layer - versões simplificada."""

    def __init__(self, raw: dict):
        if not isinstance(raw, dict):
            raise ValueError("Configuration must be a mapping")
        self.namespace: str = raw.get("namespace", "")
        if not isinstance(self.namespace, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", self.namespace):
            raise ValueError("Configuration requires a valid namespace (letters, numbers, '_' or '-')")
        source_cfg: dict = raw.get("source", {})
        if not isinstance(source_cfg, dict) or not source_cfg.get("type"):
            raise ValueError("Configuration requires an explicit source.type")

        # source type
        self.source_type: str = source_cfg["type"]

        # Build the source instance based on type
        source_name = source_cfg["type"]
        if source_name == "fake":
            self.source = FakeSource()
        elif source_name == "custom":
            # Custom source must be injected via SemanticEngine(source=...)
            # O engine levantará ValueError se source não for instanciado corretamente
            self.source = None  # type: ignore[assignment]
        elif source_name == "duckdb":
            # Connection ownership stays with the application; inject its source.
            self.source = None  # type: ignore[assignment]
        else:
            raise ValueError(
                f"Source type '{source_name}' not supported. "
                f"Use 'fake', 'custom' or 'duckdb' (injeção via engine), or add a concrete connector."
            )

        # Storage must be explicit: do not create a catalog in an implicit home directory.
        raw_storage = raw.get("storage", source_cfg.get("storage"))
        if not isinstance(raw_storage, dict) or not isinstance(raw_storage.get("uri"), str) or not raw_storage["uri"].strip():
            raise ValueError("Configuration requires an explicit storage.uri")
        self.storage_uri: str = raw_storage["uri"].strip()

        # Parse objects allowlist - keys from objects
        # The raw dict may have objects directly under namespace, or under source.objects (from YAML parser)
        objects = raw.get("objects", source_cfg.get("objects"))
        if not isinstance(objects, list) or not objects:
            raise ValueError("Configuration requires a non-empty explicit objects allowlist")
        keys: List[str] = []
        for item in objects:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str) or not item["key"].strip():
                raise ValueError("Each allowlisted object requires a non-empty canonical key")
            if not isinstance(item.get("fqn"), str) or not item["fqn"].strip():
                raise ValueError(f"Allowlisted object {item['key']!r} requires a non-empty fqn")
            key = item["key"].strip()
            if key in keys:
                raise ValueError(f"Duplicate object key in allowlist: {key}")
            keys.append(key)
        self.object_keys = tuple(keys)
        enrichment_cfg = raw.get("enrichment", {})
        if not isinstance(enrichment_cfg, dict):
            raise ValueError("Configuration enrichment must be a mapping")
        query_budget = enrichment_cfg.get("query_budget_per_object", 2)
        if isinstance(query_budget, bool) or not isinstance(query_budget, int) or query_budget < 0:
            raise ValueError("enrichment.query_budget_per_object must be a non-negative integer")
        self.enrichment_query_budget = query_budget
        relations_cfg = raw.get("relations", {})
        if not isinstance(relations_cfg, dict):
            raise ValueError("Configuration relations must be a mapping")
        self.relation_min_match_rate = relations_cfg.get("min_match_rate", 0.5)
        if (isinstance(self.relation_min_match_rate, bool) or
                not isinstance(self.relation_min_match_rate, (int, float)) or
                not 0 <= self.relation_min_match_rate <= 1):
            raise ValueError("relations.min_match_rate must be between 0 and 1")
        self.relation_query_budget_per_pair = relations_cfg.get("query_budget_per_pair", 1)
        if (isinstance(self.relation_query_budget_per_pair, bool) or
                not isinstance(self.relation_query_budget_per_pair, int) or
                self.relation_query_budget_per_pair < 0):
            raise ValueError("relations.query_budget_per_pair must be a non-negative integer")
        self.relation_max_pairs = relations_cfg.get("max_pairs_per_run", 50)
        if isinstance(self.relation_max_pairs, bool) or not isinstance(self.relation_max_pairs, int) or self.relation_max_pairs < 0:
            raise ValueError("relations.max_pairs_per_run must be a non-negative integer")

    @property
    def all_fqns(self) -> Tuple[str, ...]:
        return self.source.all_fqns()


def _parse_yaml_simple(text: str) -> dict:
    """Parse the documented YAML config shape, including nested lists."""
    import yaml

    parsed = yaml.safe_load(text)
    return parsed if isinstance(parsed, dict) else {}


def load_config(config_path: str) -> "SemanticConfig":
    """Carrega configuração a partir de um arquivo (JSON ou YAML simplificado)."""
    if not os.path.isfile(config_path):
        raise FileNotFoundError(f"Configuration file not found: {config_path}")
    with open(config_path, "r", encoding="utf-8") as f:
        text = f.read()
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        raw = _parse_yaml_simple(text)
    if not raw:
        raise ValueError("Configuration file is empty or invalid")

    return SemanticConfig(raw)


class SemanticEngine:
    """Motor principal da semantic layer.

    Orquestra: source -> normalization -> diff -> registry -> publish.
    Critérios de aceite do Incremento 1 são validados neste método.
    """

    def __init__(self, config: SemanticConfig, registry=None, source=None, llm=None):
        self.config = config
        self.llm = llm
        # Use injected source or fall back to config source_type
        if source is not None:
            self.source = source
        elif config.source_type == "fake":
            self.source = FakeSource()
        elif config.source_type == "duckdb":
            raise ValueError("DuckDB source requires injection via SemanticEngine(config, source=...) ")
        else:
            # Unknown source type: fail clearly instead of silent fallback
            raise ValueError(
                f"Source type '{config.source_type}' not supported. "
                f"Use 'fake' or inject a custom Source instance via SemanticEngine(config, source=custom_source)."
            )

        # Use injected registry or lazy-initialize with config storage URI
        if registry is not None:
            self._registry = registry
        else:
            # Create registry using storage URI from config, falling back to default
            uri = getattr(self.config, 'storage_uri', '~/.semantic_layer')
            import os
            from semantic_layer.registry import LocalStorage, Registry as _Registry
            storage = LocalStorage(os.path.expanduser(uri))
            self._registry = _Registry(storage, self.config.namespace)

    def sync(self, publish: bool = False, enrich: bool = False, relations: bool = False,
             recompute_relations: bool = False) -> Dict:
        """Executa um sync completo.

        Critérios Incremento 1:
        - 1.1: first sync, no active, publish=False -> dry_run, tudo em added, nenhum ponteiro criado
        - 1.2: dois syncs seguidos com publish -> 2nd = no_changes, active continua 1st (idempotência)
        - 1.3: objeto novo após publicar -> added=[novo], a/b com discovered_at original
        - 1.4: objeto inexistente/sem permissao -> failed, nao publica, ativo intacto
        - 1.5: leitura DDL negada -> ddl_unavailable, sync continua
        - 1.10: publish de versao existente -> FileExistsError, ponteiro nao muda (imutabilidade)
        - 1.11: activate v1 depois de v2/versao inexistente -> ativo = v1 / erro (rollback)
        """
        # 1. Carregar allowlist e descrever objetos (apenas keys da allowlist)
        allowlist = self.config.object_keys
        # Fail closed even when a config object is mutated after validation.
        if not allowlist:
            return self._failure_report("Explicit non-empty object allowlist is required")
        try:
            raw_objects = self.source.describe_many(list(allowlist))
            if not isinstance(raw_objects, dict):
                raise TypeError("Source.describe_many() must return a mapping")
        except KeyError as e:
            # A missing requested key is a per-object failure, while other
            # source exceptions remain a source-level failure.
            try:
                available = set(self.source.allowlist())
            except Exception as allowlist_error:
                return self._failure_report(
                    f"Source describe failed: {type(allowlist_error).__name__}: {allowlist_error}"
                )
            missing = set(allowlist) - available
            if not missing:
                return self._failure_report(f"Source describe failed: KeyError: {e}")
            try:
                present = [key for key in allowlist if key in available]
                raw_objects = self.source.describe_many(present) if present else {}
            except Exception as partial_error:
                return self._failure_report(
                    f"Source describe failed: {type(partial_error).__name__}: {partial_error}"
                )
        except Exception as e:
            return self._failure_report(f"Source describe failed: {type(e).__name__}: {e}")

        extras = set(raw_objects) - set(allowlist)
        if extras:
            return self._failure_report("Source returned non-allowlisted objects: " + ", ".join(sorted(map(str, extras))))
        missing_keys = set(allowlist) - set(raw_objects)

        # 2. Normalizar cada objeto
        snapshots_objects: Dict[str, ObjectSnapshot] = {}
        ddl_unavailable: List[Dict[str, str]] = []
        # Chaves da allowlist que faltam no description do source
        missing_keys: Set[str] = set()
        for key in (allowlist or []):
            if key not in raw_objects:
                missing_keys.add(key)

        # Separar missing keys que estavam no baseline (remoção) de ones que sao realmente novos (falha).
# A distincao considera se a key ainda esta no object_keys do config:
# - se object_keys NÃO inclui a key -> e remocao intencional (teste 1.3)
# - se object_keys INCLUI a key -> e falha de source incompleta (teste 1.6)
        removed_via_missing: Set[str] = set()
        truly_missing_keys: Set[str] = set()
        object_keys_set = set(self.config.object_keys) if self.config.object_keys else set()
        for key in sorted(missing_keys):
            in_object_keys = key in object_keys_set
            baseline_obj = None
            try:
                base_registry = self._registry
                base_baseline = base_registry.load_active()
                baseline_obj = base_baseline.objects.get(key) if base_baseline else None
            except Exception:
                baseline_obj = None
            if baseline_obj is not None and not in_object_keys:
                removed_via_missing.add(key)
            else:
                truly_missing_keys.add(key)

        # Initialize failed dict for truly missing keys and normalization errors
        failed: Dict[str, str] = {}
        for key in truly_missing_keys:
            failed[key] = "Allowlisted object was not found in source"

        for key, raw in raw_objects.items():
            try:
                if not isinstance(raw, dict):
                    raise TypeError("metadata must be a mapping")
                if raw.get("key") != key:
                    raise ValueError(f"metadata key {raw.get('key')!r} does not match returned key {key!r}")
                obj = normalize_object_metadata(raw)
                snapshots_objects[key] = obj
                if not raw.get("ddl_raw") and raw.get("ddl_error"):
                    ddl_unavailable.append({"key": key, "error": str(raw["ddl_error"])})
            except Exception as e:
                failed[key] = str(e)

        # 3. Construir candidate snapshot
        from semantic_layer.models import StructuralSnapshot as SS

        candidate = SS(
            version=__import__('datetime').datetime.now(
                __import__('datetime').timezone.utc
            ).strftime("%Y%m%dT%H%M%S.%fZ"),
            objects=snapshots_objects,
        )

        # 4. Carregar baseline (ativo atual)
        registry = self._registry
        baseline = registry.load_active()
        if baseline is not None:
            # Freeze unchanged objects so a later semantic-only publish does not
            # refresh structural timestamps or rewrite stable metadata.
            for key, obj in list(candidate.objects.items()):
                old = baseline.objects.get(key)
                if old is not None and old.fingerprint == obj.fingerprint:
                    candidate.objects[key] = old

        # 5. Calcular diff e report
        if not baseline:
            report = self._first_sync_report(candidate, publish=publish)
        else:
            report = self._subsequent_sync_report(baseline, candidate, publish=publish)

        # Connector diagnostics are an allowlisted projection, not free-form
        # source text: expose only known codes and the already authorized object
        # key. In particular, never echo a referenced non-allowlisted FQN.
        safe_constraint_codes={"constraint_target_not_allowlisted",
                               "constraint_target_ambiguous_in_allowlist"}
        constraint_diagnostics=[]
        for key,raw in raw_objects.items():
            if not isinstance(raw,dict):
                continue
            codes=raw.get("constraint_diagnostics",[])
            if isinstance(codes,list):
                for code in codes:
                    if isinstance(code,str) and code in safe_constraint_codes:
                        constraint_diagnostics.append({"object":key,"code":code})
        if constraint_diagnostics:
            report["constraint_diagnostics"]=constraint_diagnostics

        # Update report with removal info for keys that were in baseline but missing from source
        for key in removed_via_missing:
            if key in report.get("removed", []):
                pass  # already there
            else:
                report.setdefault("removed", []).append(key)
        # Report truly missing keys in failed
        for key in truly_missing_keys:
            failed[key] = "Allowlisted object was not found in source"

        # Never publish an incomplete candidate after a missing or invalid
        # allowlisted object. Only treat as failure if there are truly missing keys
        # (not previously active ones that are being removed).
        if truly_missing_keys or failed:
            report["status"] = "failed"
            report.setdefault("failed", {}).update(failed)
            return report

        semantic_data = None
        enrichment_report = None
        if baseline and not enrich:
            try:
                prior_semantic = registry.load_semantic(baseline.version)
                if prior_semantic:
                    unchanged = set(report.get("unchanged", []))
                    semantic_data = {
                        "schema_version": 1,
                        "entities": {k: v for k, v in prior_semantic["entities"].items() if k in unchanged},
                    }
            except Exception as exc:
                report["status"] = "failed"
                report["enrichment_failed"] = {"semantic": f"Could not preserve baseline semantic artifact: {exc}"}
                return report
        if enrich:
            if self.llm is None:
                report["status"] = "failed"
                report["enrichment_failed"] = {"llm": "StructuredLLM must be injected when enrich=True"}
                return report
            try:
                previous = registry.load_semantic(baseline.version) if baseline else {}
            except Exception as exc:
                report["status"] = "failed"
                report["enrichment_failed"] = {"semantic": f"Could not read baseline semantic artifact: {exc}"}
                return report
            entities = dict(previous.get("entities", {}))
            for removed_key in report.get("removed", []):
                entities.pop(removed_key, None)
            changed_keys = list(report.get("added", [])) + list(report.get("changed", {}).keys())
            # A prior structural-only publish can be enriched later without
            # pretending that its structure changed.
            changed_keys.extend(key for key in candidate.objects if key not in entities and key not in changed_keys)
            from semantic_layer.enrichment import enrich_object
            enriched_keys = []
            grain_checks = {}
            enrichment_failed = {}
            for key in changed_keys:
                try:
                    entity = enrich_object(
                        self.source, snapshots_objects[key], self.llm,
                        query_budget=self.config.enrichment_query_budget,
                    ).to_dict()
                    entities[key] = entity
                    enriched_keys.append(key)
                    grain_checks[key] = entity["grain_check"]
                except Exception as exc:
                    enrichment_failed[key] = f"{type(exc).__name__}: {exc}"
            if enrichment_failed:
                report["status"] = "failed"
                report["enrichment_failed"] = enrichment_failed
                return report
            semantic_data = {"schema_version": 1, "entities": entities}
            enrichment_report = {
                "status": "complete", "enriched": enriched_keys,
                "grain_checks": grain_checks,
            }
            if enriched_keys and report.get("status") == "no_changes":
                report["status"] = "published" if publish else "dry_run"

        if relations or recompute_relations:
            from semantic_layer.relations import deterministic_candidates, validate_candidates
            import hashlib, json
            def pair_key(left, right):
                return json.dumps(sorted((left,right)),separators=(",",":"),ensure_ascii=False)
            def pair_members(token):
                return json.loads(token)
            def pair_of(item):
                left, right = item.get("source"), item.get("target")
                return pair_key(left, right) if isinstance(left, str) and isinstance(right, str) else None
            overrides=[]
            try:
                overrides=registry.load_overrides().get("relationships", [])
            except Exception as exc:
                report["status"]="failed"
                report.setdefault("failed", {})["relations"] = f"Could not load relationship overrides: {exc}"
                return report
            def override_signature(token):
                scoped=[rel for rel in overrides if pair_of(rel)==token]
                raw=json.dumps(scoped,sort_keys=True,separators=(",",":"),ensure_ascii=False)
                return hashlib.sha256(raw.encode("utf-8")).hexdigest()
            forbidden={frozenset((rel.get("source"),rel.get("target"))) for rel in overrides
                       if rel.get("type")=="forbidden" and rel.get("source") and rel.get("target")}

            prior_semantic={}
            if baseline:
                try:
                    prior_semantic=registry.load_semantic(baseline.version)
                except Exception as exc:
                    report["status"]="failed"
                    report.setdefault("failed", {})["relations"] = f"Could not read baseline relationships: {exc}"
                    return report
            prior_relationships=prior_semantic.get("relationships", [])
            prior_cache=prior_semantic.get("relationship_cache", {})
            if not isinstance(prior_relationships,list):
                report["status"]="failed"
                report.setdefault("failed", {})["relations"]="Baseline relationships are corrupt"
                return report
            if not isinstance(prior_cache,dict):
                prior_cache={}

            candidates=deterministic_candidates(snapshots_objects)
            prior_pairs={pair_of(item) for item in prior_relationships if pair_of(item)}
            object_keys=set(snapshots_objects)
            import itertools
            potential_pairs={pair_key(left,right) for left,right in itertools.combinations(sorted(object_keys),2)}
            current_pairs=(potential_pairs |
                           {token for token in prior_pairs if set(pair_members(token)) <= object_keys})
            override_pairs={pair_of(item) for item in overrides if pair_of(item)}
            changed_objects=set(report.get("added",[])) | set(report.get("changed",{})) | set(report.get("removed",[]))
            all_pair_tokens=current_pairs | prior_pairs | override_pairs | set(prior_cache)
            if recompute_relations or not prior_cache:
                affected_pairs=set(current_pairs) | (prior_pairs & current_pairs)
            else:
                affected_pairs={token for token in all_pair_tokens
                    if token in current_pairs and
                    (set(pair_members(token)) & changed_objects or
                     prior_cache.get(token) != override_signature(token))}
            run_pair_tokens=sorted(affected_pairs)[:self.config.relation_max_pairs]
            run_pair_set=set(run_pair_tokens)
            removed_objects=set(report.get("removed",[]))
            # Unaffected pairs are carried exactly as loaded. Pairs touching
            # removed objects disappear; changed pairs must be recomputed.
            carried=[item for item in prior_relationships
                     if pair_of(item) not in affected_pairs and
                     not (set(pair_members(pair_of(item))) & removed_objects)]
            candidates=[item for item in candidates if pair_of(item) in run_pair_set]
            llm_rejections=0
            generated={"proposals":[],"annotations":[]}
            if self.llm is not None and affected_pairs:
                try:
                    affected_objects={key:obj for key,obj in snapshots_objects.items()
                        if any(key in pair_members(token) for token in run_pair_tokens)}
                    generated=self.llm.generate("relations", {"objects": {
                        key:{"fqn":obj.fqn,"columns":{name:col.data_type for name,col in obj.columns.items()}}
                        for key,obj in affected_objects.items()}, "candidates":candidates},
                        {"proposals":"candidate objects and existing key columns",
                         "annotations":"candidate id, answers, caution"})
                    if not isinstance(generated,dict) or set(generated)!={"proposals","annotations"}:
                        raise ValueError("relations output must contain exactly proposals and annotations")
                    if not isinstance(generated["proposals"],list) or not isinstance(generated["annotations"],list):
                        raise ValueError("relations proposals and annotations must be lists")
                    known={(c["source"],c["target"],tuple(c["source_keys"]),tuple(c["target_keys"])) for c in candidates}
                    for item in generated["proposals"]:
                        if not isinstance(item,dict) or set(item)!={"source","target","source_keys","target_keys"}:
                            llm_rejections+=1; continue
                        sk,tk=item["source_keys"],item["target_keys"]
                        if (item["source"] not in affected_objects or item["target"] not in affected_objects or
                            pair_of(item) not in run_pair_set or
                            not isinstance(sk,list) or not isinstance(tk,list) or not sk or len(sk)!=len(tk) or
                            any(k not in snapshots_objects[item["source"]].columns for k in sk) or
                            any(k not in snapshots_objects[item["target"]].columns for k in tk)):
                            llm_rejections+=1; continue
                        if all("DATE" in snapshots_objects[item["source"]].columns[k].data_type.upper() or
                               "TIME" in snapshots_objects[item["source"]].columns[k].data_type.upper() for k in sk) and all(
                               "DATE" in snapshots_objects[item["target"]].columns[k].data_type.upper() or
                               "TIME" in snapshots_objects[item["target"]].columns[k].data_type.upper() for k in tk):
                            llm_rejections+=1; continue
                        signature=(item["source"],item["target"],tuple(sk),tuple(tk))
                        if signature not in known:
                            candidates.append({**item,"origin":"llm","type":"join"}); known.add(signature)
                except Exception as exc:
                    report["status"]="failed"
                    report.setdefault("failed", {})["relations"] = f"StructuredLLM relation stage failed: {type(exc).__name__}: {exc}"
                    return report

            # Limits are over distinct object pairs per run and candidate
            # aggregate validations per pair. Carrying old results costs no queries.
            selected_pairs=list(run_pair_tokens)
            selected_candidates=[]
            for item in candidates:
                token=pair_of(item)
                if sum(1 for selected in selected_candidates if pair_of(selected)==token) < self.config.relation_query_budget_per_pair:
                    selected_candidates.append(item)
            candidates=selected_candidates
            if candidates:
                class CountingSource:
                    def __init__(self,wrapped): self.wrapped=wrapped; self.aggregate_queries=0
                    def relationship_metrics(self,*args,**kwargs):
                        self.aggregate_queries+=1
                        return self.wrapped.relationship_metrics(*args,**kwargs)
                    def __getattr__(self,name): return getattr(self.wrapped,name)
                counting_source=CountingSource(self.source)
                recomputed=validate_candidates(
                    counting_source, snapshots_objects, candidates,
                    min_match_rate=self.config.relation_min_match_rate,
                    query_budget_per_pair=self.config.relation_query_budget_per_pair,
                    forbidden_pairs=forbidden,
                    entities=(semantic_data or {}).get("entities", {}),
                )
                aggregate_queries=counting_source.aggregate_queries
            else:
                recomputed=[]
                aggregate_queries=0
            if self.llm is not None and generated["annotations"]:
                by_id={r["id"]:r for r in recomputed}
                for annotation in generated["annotations"]:
                    if (not isinstance(annotation,dict) or set(annotation)!={"id","answers","caution"} or
                        annotation.get("id") not in by_id or not isinstance(annotation.get("answers"),list) or
                        any(not isinstance(x,str) for x in annotation["answers"]) or not isinstance(annotation.get("caution"),str)):
                        llm_rejections+=1; continue
                    rel=by_id[annotation["id"]]
                    rel["answers"]=annotation["answers"]
                    if annotation["caution"]:
                        rel["caution"]=(rel["caution"]+"; " if rel["caution"] else "")+annotation["caution"]
            uncomputed_tokens=affected_pairs-{pair_of(item) for item in recomputed}
            evaluated_tokens={pair_of(item) for item in recomputed}
            for item in prior_relationships:
                token=pair_of(item)
                if token in uncomputed_tokens and token in current_pairs:
                    stale=dict(item)
                    stale.update({"verdict":"not_checked","served":False,"metrics":{},
                                  "caution":"affected pair not revalidated because the run budget was exhausted"})
                    recomputed.append(stale)
            relation_results=carried+recomputed
            relation_cache={token:override_signature(token) for token in current_pairs
                            if token in run_pair_set or (token not in affected_pairs and token in prior_cache)}
            relation_summary={"pairs_computed":len(evaluated_tokens),
                "pairs_carried":len({pair_of(r) for r in carried}),
                "aggregate_queries":aggregate_queries,
                "pairs_deferred_budget":len(affected_pairs-set(selected_pairs)),
                "llm_proposals_rejected":llm_rejections,
                "pairs_forbidden_skipped":sum("forbidden" in r.get("caution","") for r in relation_results),
                "accepted":sum(r.get("verdict")=="accepted" for r in relation_results),
                "warning_many_to_many":sum(r.get("verdict")=="warning_many_to_many" for r in relation_results),
                "below_threshold":sum(r.get("verdict")=="below_threshold" for r in relation_results)}
            # Keep semantic entities and add relation state to the same immutable artifact.
            if semantic_data is None:
                semantic_data={"schema_version":1,"entities":dict(prior_semantic.get("entities",{}))}
            semantic_data["relationships"]=relation_results
            semantic_data["relationship_cache"]=relation_cache
            report["relations"]={**relation_summary,"items":relation_results}

        # DDL access is best-effort: retain valid metadata and explicitly report
        # which objects lack DDL, including the connector's original reason.
        report["ddl_unavailable"] = ddl_unavailable

        # 6. Publicar se solicitado (APENAS UMA VEZ, após o report ser gerado)
        if publish:
            # Usa o registry injetado via _registry (já criado no __init__ se não houvesse injeção)
            registry = self._registry
            try:
                publish_report = registry.publish(candidate, semantic_data=semantic_data)
            except RuntimeError as exc:
                # Another publisher may win after this sync computed its preview.
                # Return an explicit conflict and do not expose the stale preview
                # as if it described the published state.
                try:
                    active_after_conflict = registry.load_active()
                    current_baseline = active_after_conflict.version if active_after_conflict else None
                except Exception as read_error:
                    current_baseline = None
                    exc = RuntimeError(f"{exc}; could not reload active pointer: {read_error}")
                return {
                    "status": "failed",
                    "baseline": current_baseline,
                    "candidate": candidate.version,
                    "added": [],
                    "changed": {},
                    "removed": [],
                    "unchanged": [],
                    "failed": {"publish": f"Concurrent publication conflict: {exc}"},
                    "ddl_unavailable": ddl_unavailable,
                    "override_conflicts": report.get("override_conflicts", []),
                    "constraint_diagnostics": report.get("constraint_diagnostics", []),
                }
            except Exception as exc:
                # Artifact persistence is part of publication. Surface the
                # original failure while Registry keeps the previous pointer.
                report["status"] = "failed"
                report.setdefault("failed", {})["publish"] = (
                    f"{type(exc).__name__}: {exc}"
                )
                return report
            # Merge reports: prefer report values, override with publish_report where available
            merged = {
                "status": publish_report.get("status", report.get("status", "unknown")),
                "baseline": publish_report.get("baseline", report.get("baseline")),
                "candidate": publish_report.get("candidate", report.get("candidate")),
                "added": publish_report.get("added", report.get("added", [])),
                "changed": publish_report.get("changed", report.get("changed", {})),
                "removed": publish_report.get("removed", report.get("removed", [])),
                "unchanged": publish_report.get("unchanged", report.get("unchanged", [])),
                "failed": publish_report.get("failed", report.get("failed", {})),
                "ddl_unavailable": report["ddl_unavailable"],
                "override_conflicts": publish_report.get(
                    "override_conflicts", report.get("override_conflicts", [])
                ),
            }
            if "relations" in report:
                merged["relations"] = report["relations"]
            if "constraint_diagnostics" in report:
                merged["constraint_diagnostics"] = report["constraint_diagnostics"]
            if enrichment_report is not None:
                merged["enrichment"] = enrichment_report
            return merged

        if enrichment_report is not None:
            report["enrichment"] = enrichment_report
        return report

    def load_active(self):
        """Load the active structural snapshot for read-only runtime use."""
        return self._registry.load_active()

    def load_view(self, ttl_seconds: Optional[int] = None):
        """Create a cached read-only catalog view for this namespace."""
        from semantic_layer.runtime import RuntimeView
        ttl = 600 if ttl_seconds is None else ttl_seconds
        return RuntimeView(self._registry.storage, self._registry.namespace, ttl_seconds=ttl)

    def load_semantic(self) -> Dict:
        """Load the active generated semantic artifact, if one was published."""
        return self._registry.load_semantic()

    def _failure_report(self, message: str) -> Dict:
        """Return a consistent failure report without publishing a candidate."""
        baseline_version = None
        try:
            active = self._registry.load_active()
            baseline_version = active.version if active else None
        except Exception:
            pass
        return {
            "status": "failed",
            "baseline": baseline_version,
            "candidate": None,
            "added": [],
            "changed": {},
            "removed": [],
            "unchanged": [],
            "failed": {"source": message},
            "override_conflicts": [],
        }

    def _first_sync_report(self, candidate, publish: bool) -> Dict:
        """Sync inicial: sem baseline existente (1.1)."""
        report: Dict = {
            "status": "dry_run" if not publish else "published",
            "baseline": None,
            "candidate": candidate.version,
            "added": list(candidate.objects.keys()),
            "changed": {},
            "removed": [],
            "unchanged": [],
            "failed": {},
            "override_conflicts": [],
        }

        return report

    def _subsequent_sync_report(
        self, baseline, candidate, publish: bool,
    ) -> Dict:
        """Sync subsequente: compara com baseline (1.2, 1.3, etc.)."""
        from semantic_layer.diff import diff_structural

        diff = diff_structural(baseline, candidate)

        report: Dict = {
            "status": (
                "dry_run"
                if not publish and diff["status"] == "published"
                else diff["status"]
            ),
            "baseline": baseline.version,
            "candidate": candidate.version,
            "added": diff.get("added", []),
            "changed": diff.get("changed", {}),
            "removed": diff.get("removed", []),
            "unchanged": diff.get("unchanged", []),
            "failed": diff.get("failed", {}),
            "override_conflicts": [],
        }

        return report
