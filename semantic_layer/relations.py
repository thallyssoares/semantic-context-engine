"""Build-time relationship candidates and evidence-based validation."""
from __future__ import annotations

import re


def _norm(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def deterministic_candidates(objects: dict) -> list[dict]:
    """Generate name and declared-constraint candidates (D19/D24/D25)."""
    keys=list(objects)
    candidates=[]
    for i,left_key in enumerate(keys):
        left=objects[left_key]
        for right_key in keys[i+1:]:
            right=objects[right_key]
            left_cols={}
            right_cols={}
            for name in left.columns:
                normalized=_norm(name)
                if normalized:
                    left_cols.setdefault(normalized,[]).append(name)
            for name in right.columns:
                normalized=_norm(name)
                if normalized:
                    right_cols.setdefault(normalized,[]).append(name)
            # A normalized name is safe only when it identifies one real
            # column on each side. Never pick an arbitrary collision winner.
            matches=[(names[0],right_cols[normalized][0])
                     for normalized,names in left_cols.items()
                     if len(names)==1 and len(right_cols.get(normalized,[]))==1]
            matches=[p for p in matches if "DATE" not in left.columns[p[0]].data_type.upper()
                     and "TIME" not in left.columns[p[0]].data_type.upper()
                     and "DATE" not in right.columns[p[1]].data_type.upper()
                     and "TIME" not in right.columns[p[1]].data_type.upper()]
            if matches:
                candidates.append({"source":left_key,"target":right_key,
                    "source_keys":[p[0] for p in matches],"target_keys":[p[1] for p in matches],
                    "origin":"deterministic","type":"join"})
    # D28 lineage matches SCHEMA.OBJECT across databases; it is surfaced as
    # structural evidence only and validate_candidates never scans it.
    by_schema_object={".".join(obj.fqn.upper().split(".")[-2:]):key for key,obj in objects.items()}
    suffix_groups={}
    for key,obj in objects.items():
        parts=obj.fqn.upper().split(".")
        if len(parts)>=3:
            suffix_groups.setdefault(".".join(parts[-2:]),[]).append((key,parts[0]))
    for group in suffix_groups.values():
        for i,(left,left_catalog) in enumerate(group):
            for right,right_catalog in group[i+1:]:
                if left_catalog!=right_catalog:
                    candidates.append({"source":left,"target":right,"source_keys":[],
                        "target_keys":[],"origin":"lineage","type":"lineage",
                        "environment_mismatch":True})
    for source_key,obj in objects.items():
        for dep in getattr(obj,"dependencies",set()) or ():
            suffix=".".join(str(dep).upper().split(".")[-2:])
            target_key=by_schema_object.get(suffix)
            if target_key and source_key!=target_key:
                candidates.append({"source":source_key,"target":target_key,
                    "source_keys":[],"target_keys":[],"origin":"lineage","type":"lineage"})
    # D19: constraints are evidence, never verdicts. Only explicit allowlisted
    # targets with existing, unique key columns become candidates; validation
    # still runs through validate_candidates and the aggregate Source method.
    for source_key,obj in objects.items():
        for constraint in getattr(obj,"declared_constraints",[]) or []:
            if not isinstance(constraint,dict) or constraint.get("type")!="foreign_key":
                continue
            target_key=constraint.get("target")
            source_keys=constraint.get("columns")
            target_keys=constraint.get("target_columns")
            if (target_key not in objects or not isinstance(source_keys,list) or
                    not isinstance(target_keys,list) or not source_keys or
                    len(source_keys)!=len(target_keys) or
                    len(set(source_keys))!=len(source_keys) or
                    len(set(target_keys))!=len(target_keys) or
                    any(k not in obj.columns for k in source_keys) or
                    any(k not in objects[target_key].columns for k in target_keys)):
                continue
            candidates.append({"source":source_key,"target":target_key,
                "source_keys":list(source_keys),"target_keys":list(target_keys),
                "origin":"declared","type":"join"})
    # If name inference and a constraint describe the same directed key pair,
    # keep one candidate and retain the declared provenance.
    unique={}
    for candidate in candidates:
        signature=(candidate.get("source"),candidate.get("target"),
                   tuple(candidate.get("source_keys",[])),tuple(candidate.get("target_keys",[])),
                   candidate.get("type"))
        existing=unique.get(signature)
        if existing is None or candidate.get("origin")=="declared":
            unique[signature]=candidate
    return list(unique.values())


def validate_candidates(source, objects: dict, candidates: list[dict], *, min_match_rate: float,
                        query_budget_per_pair: int, forbidden_pairs: set[tuple[str,str]] = frozenset(),
                        entities: dict | None = None) -> list[dict]:
    """Validate each candidate through source aggregate capability; proposals never self-approve."""
    results=[]
    for candidate in candidates:
        left_key,right_key=candidate["source"],candidate["target"]
        pair=frozenset((left_key,right_key))
        base={**candidate,"id":f"{left_key}__{right_key}__"+"_".join(candidate["source_keys"]),
              "conditions":[],"aggregate_first":None,"answers":[],"caution":"",
              "served":False,"metrics":{},"verdict":"not_checked"}
        if pair in forbidden_pairs:
            base.update({"verdict":"rejected","caution":"forbidden by human override"})
            results.append(base); continue
        if candidate.get("type")=="lineage":
            base.update({"origin":"lineage","verdict":"not_checked","caution":"lineage is structural evidence, not data validation"})
            left_fqn=objects[left_key].fqn.upper().split(".")
            right_fqn=objects[right_key].fqn.upper().split(".")
            base["environment_mismatch"]=(candidate.get("environment_mismatch",False) or
                                            (len(left_fqn)>=2 and len(right_fqn)>=2 and
                                            left_fqn[-2:] == right_fqn[-2:] and
                                            left_fqn[0] != right_fqn[0]))
            if base["environment_mismatch"]:
                base["caution"] += "; environment_mismatch"
            results.append(base); continue
        source_keys=candidate.get("source_keys")
        target_keys=candidate.get("target_keys")
        if (not isinstance(source_keys,list) or not isinstance(target_keys,list) or
                not source_keys or len(source_keys)!=len(target_keys) or
                len(set(source_keys))!=len(source_keys) or len(set(target_keys))!=len(target_keys) or
                any(key not in objects[left_key].columns for key in source_keys) or
                any(key not in objects[right_key].columns for key in target_keys)):
            base["caution"]="invalid or duplicate relationship key columns; aggregate query skipped"
            results.append(base); continue
        if query_budget_per_pair < 1 or not callable(getattr(source,"relationship_metrics",None)):
            base["caution"]="aggregate validation unavailable or pair query budget is zero"
            results.append(base); continue
        try:
            metrics=source.relationship_metrics(objects[left_key],objects[right_key],
                                                candidate["source_keys"],candidate["target_keys"])
        except PermissionError as exc:
            base["caution"]=f"validation permission unavailable: {exc}"
            results.append(base); continue
        except Exception as exc:
            base["caution"]=f"aggregate validation failed: {type(exc).__name__}: {exc}"
            results.append(base); continue
        base["metrics"]=metrics
        good=min(metrics["source_match_rate"],metrics["target_match_rate"]) > min_match_rate
        if not good:
            base["verdict"]="below_threshold"
            base["caution"]=f"match below configured minimum {min_match_rate:g}"
        elif metrics["fanout"] > 1:
            base["verdict"]="warning_many_to_many"
            left_entity=(entities or {}).get(left_key,{})
            right_entity=(entities or {}).get(right_key,{})
            left_check=left_entity.get("grain_check",{}).get("status")
            right_check=right_entity.get("grain_check",{}).get("status")
            left_grain=set(left_entity.get("grain",[])) if left_check in {"verified","corrected"} else set()
            right_grain=set(right_entity.get("grain",[])) if right_check in {"verified","corrected"} else set()
            left_extra=left_grain-set(candidate["source_keys"])
            right_extra=right_grain-set(candidate["target_keys"])
            if left_extra and not right_extra:
                base["aggregate_first"]=left_key
            elif right_extra and not left_extra:
                base["aggregate_first"]=right_key
            base["served"]=True
            base["caution"]="join multiplies rows; aggregate_first is based on verified entity grain where available"
        else:
            base["verdict"]="accepted"
            base["served"]=True
        results.append(base)
    return results
