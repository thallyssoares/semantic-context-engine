"""Read-only runtime catalog view over a published namespace."""
from __future__ import annotations

import time
from collections import defaultdict

from semantic_layer.registry import Registry


class RuntimeView:
    """Cached, read-only catalog view. It never creates directories or writes."""

    def __init__(self, storage, namespace: str, ttl_seconds: int = 600):
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds < 0:
            raise ValueError("ttl_seconds must be a non-negative integer")
        self._registry = Registry(storage, namespace)
        self._ttl = ttl_seconds
        self._loaded_at = 0.0
        self._snapshot = None
        self._semantic = {}
        self._overrides = {"schema_version": 1, "relationships": []}
        self._stale = False

    @classmethod
    def from_storage(cls, storage, namespace: str, ttl_seconds: int = 600):
        return cls(storage, namespace, ttl_seconds)

    def _refresh(self):
        now = time.monotonic()
        if self._snapshot is not None and now - self._loaded_at < self._ttl:
            return True, None
        try:
            snapshot = self._registry.load_active()
            if snapshot is None:
                raise FileNotFoundError("No active catalog snapshot")
            semantic = self._registry.load_semantic(snapshot.version)
            overrides = self._registry.load_overrides()
            self._snapshot, self._semantic, self._overrides = snapshot, semantic, overrides
            self._loaded_at = now
            self._stale = False
            return True, None
        except Exception as exc:
            if self._snapshot is not None:
                self._stale = True
                return True, f"{type(exc).__name__}: catalog storage unavailable; serving cached snapshot"
            return False, f"{type(exc).__name__}: {exc}"

    def index(self):
        ok, reason = self._refresh()
        if not ok:
            return {"disponivel": False, "motivo": reason}
        return [{"chave": key, "tabela": obj.fqn,
                 "descricao": self._entity(key).get("description") or obj.description or obj.hint or ""}
                for key, obj in self._snapshot.objects.items()]

    def detail(self, objects, columns=None):
        ok, reason = self._refresh()
        if not ok:
            return {"disponivel": False, "motivo": reason}
        if not isinstance(objects, (list, tuple)) or not 1 <= len(objects) <= 3:
            return {"disponivel": False, "motivo": "Informe de 1 a 3 objetos."}
        if any(not isinstance(key, str) for key in objects):
            return {"disponivel": False, "motivo": "As chaves de objeto devem ser texto."}
        if len(set(objects)) != len(objects):
            return {"disponivel": False, "motivo": "Objetos duplicados não são aceitos."}
        missing = [key for key in objects if key not in self._snapshot.objects]
        if missing:
            return {"disponivel": False, "motivo": "Objeto ausente no catálogo: " + ", ".join(missing)}
        if columns is not None and (not isinstance(columns, (list, tuple)) or
                                    any(not isinstance(c, str) for c in columns)):
            return {"disponivel": False, "motivo": "colunas deve ser uma lista de nomes."}

        conflicts = []
        details = []
        for key in objects:
            obj = self._snapshot.objects[key]
            entity = self._entity(key)
            override = self._object_overrides().get(key, {})
            fields = dict(entity)
            # Human edits replace inferred values only after their references
            # are checked against the active structural snapshot.
            for field in ("description", "grain", "time_column", "limitations"):
                if field not in override:
                    continue
                refs = override[field] if field == "grain" else ([override[field]] if field == "time_column" else [])
                bad = [ref for ref in refs if ref not in obj.columns]
                if bad:
                    conflicts.append({"override_id": key, "field": field, "reason": "column_reference_missing"})
                else:
                    fields[field] = override[field]
            semantic_columns = {item.get("name"): dict(item) for item in entity.get("columns", [])
                                if isinstance(item, dict) and isinstance(item.get("name"), str)}
            for unknown_column in set(override.get("columns", {})) - set(obj.columns):
                conflicts.append({"override_id": key, "column": unknown_column,
                                  "field": "column_override", "reason": "column_reference_missing"})
            requested = set(columns or [])
            families = {family: list(names) for family, names in fields.get("families", {}).items()
                        if isinstance(family, str) and isinstance(names, list)}
            out = {"chave": key, "tabela": obj.fqn,
                   "grao": fields.get("grain", []),
                   "coluna_tempo": fields.get("time_column"),
                   "limitacoes": fields.get("limitations", []),
                   "colunas_por_familia": families}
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
                merged = {"coluna": name, "tipo": meta.data_type,
                          "papel": co.get("role", sm.get("role")),
                          "familia": co.get("family", sm.get("family"))}
                formula = co.get("formula", {})
                refs = formula.get("recompute_from", co.get("recompute_from", sm.get("recompute_from", [])))
                if refs:
                    if all(ref in obj.columns for ref in refs):
                        merged["recalcular_de"] = list(refs)
                        if formula.get("expression"):
                            merged["formula"] = formula["expression"]
                    else:
                        conflicts.append({"override_id": key, "column": name,
                                          "field": "recompute_from", "reason": "column_reference_missing"})
                        # Do not serve an unsafe formula inherited from either layer.
                if columns is not None and name in requested:
                    merged["descricao"] = co.get("description", sm.get("description", meta.comment or ""))
                columns_out.append(merged)
            if columns is not None:
                unknown = requested - set(obj.columns)
                for name in sorted(unknown):
                    conflicts.append({"override_id": key, "column": name,
                                      "field": "requested_column", "reason": "column_reference_missing"})
                out["colunas"] = [c for c in columns_out if c["coluna"] in requested]
            else:
                out["colunas"] = [{k: v for k, v in c.items() if k != "descricao"} for c in columns_out]
            out["taxas_nunca_somar"] = [
                {k: c[k] for k in ("coluna", "recalcular_de", "formula") if k in c}
                for c in columns_out if c.get("papel") == "non_additive_measure" and c.get("recalcular_de")]
            out["hierarquias"] = fields.get("hierarchies", [])
            details.append(out)

        relations, relation_conflicts = self._relations(set(objects))
        conflicts.extend(relation_conflicts)
        within, outside = [], []
        for rel in relations:
            pair = {rel.get("source"), rel.get("target")}
            full = pair <= set(objects)
            if full:
                within.append(self._full_relation(rel))
            elif pair & set(objects):
                outside.append(self._short_relation(rel, set(objects)))
        outside = self._best_two_per_pair(outside)
        result = {"disponivel": True, "objetos": details,
                  "cruzamentos_entre_eles": within,
                  "cruzamentos_com_outros": outside,
                  "override_conflicts": conflicts}
        if self._stale:
            result["estado"] = "stale"
        return result

    def as_tool(self, objects=None, columns=None):
        try:
            if objects is None:
                return self.index()
            return self.detail(objects, columns)
        except Exception as exc:
            return {"disponivel": False,
                    "motivo": f"Catalog view unavailable: {type(exc).__name__}: {exc}"}

    def _entity(self, key):
        entities = self._semantic.get("entities", {})
        item = entities.get(key, {}) if isinstance(entities, dict) else {}
        return item if isinstance(item, dict) else {}

    def _object_overrides(self):
        # `objects` is the implemented storage key; `entities` is the v0.2
        # wording. Support both without changing the stored human artifact.
        return {**self._overrides.get("objects", {}), **self._overrides.get("entities", {})}

    def _relations(self, requested):
        generated = self._semantic.get("relationships", [])
        generated = generated if isinstance(generated, list) else []
        valid_generated = [r for r in generated if isinstance(r, dict)]
        human = self._overrides.get("relationships", [])
        chosen = {}
        conflicts = []
        for rel in human:
            src, dst = rel.get("source"), rel.get("target")
            if src not in self._snapshot.objects or dst not in self._snapshot.objects:
                conflicts.append({"override_id": rel.get("id"), "reason": "object_reference_missing"})
                continue
            bad = (any(c not in self._snapshot.objects[src].columns for c in rel.get("source_columns", [])) or
                   any(c not in self._snapshot.objects[dst].columns for c in rel.get("target_columns", [])))
            if bad:
                conflicts.append({"override_id": rel.get("id"), "reason": "column_reference_missing"})
                continue
            token = frozenset((src, dst))
            # Existing generated records for this object pair lose precedence
            # to the validated human instruction.
            chosen[token] = {"id": rel["id"], "type": rel["type"], "source": src,
                "target": dst, "source_keys": rel.get("source_columns", []),
                "target_keys": rel.get("target_columns", []), "origin": "override",
                # A human prohibition is retained as an audit record, but it
                # must never be presented as a join the consumer may use.
                "verdict": "forbidden" if rel["type"] == "forbidden" else "not_checked",
                "served": rel["type"] != "forbidden",
                "caution": rel.get("reason"), "metrics": {}}
        result = []
        human_pairs = set(chosen)
        for rel in valid_generated:
            token = frozenset((rel.get("source"), rel.get("target")))
            if token not in human_pairs:
                result.append(rel)
        result.extend(chosen.values())
        return result, conflicts

    @staticmethod
    def _full_relation(rel):
        metrics = rel.get("metrics") if isinstance(rel.get("metrics"), dict) else {}
        return {"id": rel.get("id"), "tipo": rel.get("type"),
                "origem": rel.get("source"), "destino": rel.get("target"),
                "chaves_origem": rel.get("source_keys", []),
                "chaves_destino": rel.get("target_keys", []),
                "condicoes": rel.get("conditions", []), "veredito": rel.get("verdict"),
                "match": metrics.get("source_match_rate"),
                "match_destino": metrics.get("target_match_rate"),
                "cardinalidade": metrics.get("cardinality"),
                "fanout": metrics.get("fanout"),
                "agregar_antes": rel.get("aggregate_first"),
                "cuidado": rel.get("caution"), "serve_para": rel.get("answers", []),
                "servida": rel.get("served", False)}

    @staticmethod
    def _short_relation(rel, requested):
        metrics = rel.get("metrics") if isinstance(rel.get("metrics"), dict) else {}
        counterpart = rel.get("target") if rel.get("source") in requested else rel.get("source")
        return {"com": counterpart, "tipo": rel.get("type"),
                "chaves": [rel.get("source_keys", []), rel.get("target_keys", [])],
                "cardinalidade": metrics.get("cardinality"),
                "so_quando": rel.get("conditions", []), "veredito": rel.get("verdict"),
                "fanout": metrics.get("fanout"),
                "servida": rel.get("served", False),
                "_par": tuple(sorted((str(rel.get("source")), str(rel.get("target")))))}

    @staticmethod
    def _best_two_per_pair(relations):
        groups = defaultdict(list)
        for rel in relations:
            groups[rel.get("_par")].append(rel)
        result = []
        for items in groups.values():
            items.sort(key=lambda r: (r.get("veredito") != "accepted",
                                      r.get("fanout") if isinstance(r.get("fanout"), (int, float)) else float("inf"),
                                      r.get("tipo") == "lineage"))
            result.extend({k: v for k, v in item.items() if k != "_par"} for item in items[:2])
        return result
