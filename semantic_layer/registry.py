from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple

from semantic_layer.diff import diff_structural
from semantic_layer.models import (
    ObjectSnapshot,
    Overrides,
    RelationshipOverride,
    StructuralSnapshot,
)

_UNSPECIFIED_POINTER = object()


class StorageProtocol:
    """Protocolo mínimo de storage para o registry.

    Implementação concreta: LocalStorage (filesystem).
    Apenas leitura no runtime; escrita somente na publicação.
    """

    def __init__(self, base_dir: str = "~/.semantic_layer"):
        import os
        self.base_dir = os.path.expanduser(base_dir)

    def _path(self, filename: str) -> str:
        path = os.path.abspath(os.path.join(self.base_dir, filename))
        if os.path.commonpath((os.path.abspath(self.base_dir), path)) != os.path.abspath(self.base_dir):
            raise ValueError("Storage key escapes base directory")
        return path

    def read_json(self, filename: str) -> dict:
        path = self._path(filename)
        if not os.path.exists(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError(f"Corrupt JSON mapping: {filename}")
        return data

    def write_json(self, filename: str, data: dict) -> None:
        path = self._path(filename)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def write_json_exclusive(self, filename: str, data: dict) -> None:
        path = self._path(filename)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".snapshot-", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            # Hard-link creation is atomic and fails if destination exists.
            os.link(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def compare_and_swap_json(self, filename: str, expected: Optional[dict], value: dict) -> bool:
        """Atomically replace JSON iff current bytes still represent expected."""
        path = self._path(filename)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lock_path = path + ".lock"
        with open(lock_path, "a+b") as lock:
            try:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            except ImportError:
                raise RuntimeError("Local CAS requires POSIX file locking")
            current = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as stream:
                    current = json.load(stream)
            if current != expected:
                return False
            fd, tmp = tempfile.mkstemp(prefix=".active-", dir=os.path.dirname(path))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(value, stream, indent=2, ensure_ascii=False)
                    stream.flush(); os.fsync(stream.fileno())
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
            return True


class LocalStorage(StorageProtocol):
    """Armazenamento em filesystem local.

    Extende StorageProtocol com persistência em disco.
    """

    pass  # Inherits all methods from StorageProtocol


class Registry:
    """Gerencia snapshots imutáveis, ponteiro ativo e overrides.

    Estrutura no storage:
      <root>/<namespace>/active.json          -> ponteiro para versão ativa
      <root>/<namespace>/snapshots/<version>/ -> snapshots imutáveis
      <root>/<namespace>/overrides/overrides.yaml  -> overrides humanos
    """

    def __init__(self, storage: StorageProtocol, namespace: str = "demo"):
        self.storage = storage
        self.namespace = namespace
        if not re.fullmatch(r"[A-Za-z0-9_-]+", namespace):
            raise ValueError("Invalid namespace")
        self._root = os.path.join(storage.base_dir, namespace)

    @property
    def active_path(self) -> str:
        return os.path.join(self._root, "active.json")

    @property
    def snapshots_dir(self) -> str:
        return os.path.join(self._root, "snapshots")

    @property
    def overrides_path(self) -> str:
        return os.path.join(self._root, "overrides", "overrides.yaml")

    def load_active(self) -> Optional[StructuralSnapshot]:
        """Carrega o snapshot ativo (ponteiro)."""
        active_rel = os.path.join(self.namespace, "active.json")
        active_file = os.path.join(self.storage.base_dir, active_rel)
        if not os.path.exists(active_file):
            return None
        data = self.storage.read_json(active_rel)
        if not isinstance(data.get("version"), str) or not re.fullmatch(r"[A-Za-z0-9T._-]+Z?", data["version"]):
            raise ValueError("Corrupt active pointer: invalid version")
        version = data["version"]
        snapshot = self.load_snapshot(version)
        if snapshot is None:
            raise ValueError(f"Corrupt active pointer: snapshot {version!r} is missing")
        return snapshot

    def load_snapshot(self, version: str) -> Optional[StructuralSnapshot]:
        """Carrega um snapshot específico por versão (imutável)."""
        if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9T._-]+Z?", version):
            raise ValueError("Invalid snapshot version")
        snap_path = os.path.join(self.snapshots_dir, version, "structural.json")
        data = self.storage.read_json(snap_path)
        if not os.path.exists(os.path.join(self.storage.base_dir, snap_path)):
            return None
        if not isinstance(data.get("version"), str) or data["version"] != version or not isinstance(data.get("objects"), dict):
            raise ValueError(f"Corrupt snapshot {version!r}")

        # Reconstruir objects
        objects: Dict[str, ObjectSnapshot] = {}
        for key, obj_data in data.get("objects", {}).items():
            # Reconstruir ColumnMeta
            columns: Dict[str, ObjectSnapshot.columns.__class__] = {}
            for col_name, col_data in obj_data.get("columns", {}).items():
                from semantic_layer.models import ColumnMeta as _CM

                columns[col_name] = _CM(
                    name=col_data.get("name", col_name),
                    data_type=col_data.get("data_type", "VARCHAR"),
                    nullable=col_data.get("nullable", True),
                    comment=col_data.get("comment"),
                )

            objects[key] = ObjectSnapshot(
                key=obj_data["key"],
                fqn=obj_data["fqn"],
                object_type=obj_data["object_type"],
                description=obj_data.get("description"),
                hint=obj_data.get("hint"),
                table_comment=obj_data.get("table_comment"),
                columns=columns,
                ddl_canonical=obj_data["ddl_canonical"],
                ddl_raw=obj_data.get("ddl_raw", ""),
                ddl_error=obj_data.get("ddl_error"),
                dependencies=obj_data.get("dependencies", set()),
                variant_keys=obj_data.get("variant_keys", []),
                declared_constraints=obj_data.get("declared_constraints", []),
                fingerprint=obj_data["fingerprint"],
                discovered_at=obj_data.get("discovered_at", ""),
            )

        return StructuralSnapshot(
            version=data.get("version", ""),
            published_at=data.get("published_at"),
            objects=objects,
            discovered_order=tuple(data.get("discovered_order", [])),
        )

    def load_semantic(self, version: Optional[str] = None) -> dict:
        """Read the machine-generated semantic artifact for a snapshot version."""
        if version is None:
            active = self.load_active()
            if active is None:
                return {}
            version = active.version
        if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9T._-]+Z?", version):
            raise ValueError("Invalid snapshot version")
        rel = os.path.join(self.namespace, "snapshots", version, "semantic.json")
        path = os.path.join(self.storage.base_dir, rel)
        if not os.path.exists(path):
            return {}
        data = self.storage.read_json(rel)
        if data.get("schema_version") != 1 or not isinstance(data.get("entities"), dict):
            raise ValueError(f"Corrupt semantic snapshot {version!r}")
        return data

    def save_active(self, snapshot: StructuralSnapshot, published: bool = False, expected_pointer=_UNSPECIFIED_POINTER, semantic_data: Optional[dict] = None) -> None:
        """Salva o snapshot como ativo (ponteiro).

        Ordens seguras: snapshot persistido primeiro; ativo só atualizado se persistir.
        Serializa tudo uma única vez; escreve structural.json uma única vez (incluso objeto vazio).
        Recusa versão já existente; só então troca o ponteiro ativo.
        Uses getattr for optional attributes to support duck-typed snapshots.
        """
        import datetime as _dt
        import json as _json

        published_at_value = getattr(snapshot, "published_at", None) or _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        version = getattr(snapshot, "version", "") or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")

        # 1. Persistir snapshot imutável primeiro (se published=True)
        if published:
            snap_dir = os.path.join(self.snapshots_dir, version)
            snap_path = os.path.join(snap_dir, "structural.json")

            # Recusa sobrescrever versão já existente (protege imutabilidade)
            if not re.fullmatch(r"[A-Za-z0-9T._-]+Z?", version):
                raise ValueError("Invalid snapshot version")

            # Serializa objects (fora do loop - builds full dict once, incluso caso vazio)
            objects_serialized: Dict = {}
            for key, obj in snapshot.objects.items():
                columns_dict: Dict = {}
                for col_name, col in obj.columns.items():
                    columns_dict[col_name] = {
                        "name": col.name,
                        "data_type": col.data_type,
                        "nullable": col.nullable,
                        "comment": col.comment,
                    }
                vk_list = []
                for vk in obj.variant_keys:
                    vk_list.append({
                        "column": vk.column,
                        "discriminator": vk.discriminator,
                        "key": vk.key,
                        "value_type": vk.value_type,
                    })
                objects_serialized[key] = {
                    "key": obj.key,
                    "fqn": getattr(obj, "fqn", ""),
                    "object_type": getattr(obj, "object_type", ""),
                    "description": getattr(obj, "description", ""),
                    "hint": getattr(obj, "hint", ""),
                    "table_comment": getattr(obj, "table_comment", ""),
                    "columns": {
                        c_name: {"name": c_name, "data_type": getattr(col, "data_type", "VARCHAR"), "nullable": getattr(col, "nullable", True), "comment": getattr(col, "comment", None)}
                        for c_name, col in obj.columns.items()
                    },
                    "ddl_canonical": getattr(obj, "ddl_canonical", ""),
                    "ddl_raw": getattr(obj, "ddl_raw", ""),
                    "ddl_error": getattr(obj, "ddl_error", ""),
                    "dependencies": list(getattr(obj, "dependencies", set())),
                    "variant_keys": getattr(obj, "variant_keys", []),
                    "declared_constraints": getattr(obj, "declared_constraints", []),
                    "fingerprint": getattr(obj, "fingerprint", ""),
                    "discovered_at": getattr(obj, "discovered_at", ""),
                }

            structural_data = {
                "version": version,
                "published_at": published_at_value,
                "objects": objects_serialized,
                "discovered_order": list(getattr(snapshot, "discovered_order", ())),
            }

            # Escreve structural.json uma única vez (even if zero objects -> {})
            try:
                if hasattr(self.storage, "write_json_exclusive"):
                    self.storage.write_json_exclusive(snap_path, structural_data)
                else:
                    self.storage.write_json(snap_path, structural_data)
            except Exception:
                # Falha ao salvar snapshot -> não atualiza ponteiro ativo
                raise

            if semantic_data is not None:
                if semantic_data.get("schema_version") != 1 or not isinstance(semantic_data.get("entities"), dict):
                    raise ValueError("Invalid semantic snapshot payload")
                semantic_path = os.path.join(self.snapshots_dir, version, "semantic.json")
                self.storage.write_json_exclusive(semantic_path, semantic_data)

        # 2. Salvar active.json (ponteiro) APENAS se snapshot persistiu
        # Usa storage.write_json para consistência com load_active e atomicidade
        active_rel_path = os.path.join(self.namespace, "active.json")
        active_file = os.path.join(self.storage.base_dir, active_rel_path)
        expected = expected_pointer
        if expected is _UNSPECIFIED_POINTER:
            expected = None
            if os.path.exists(active_file):
                with open(active_file, encoding="utf-8") as stream:
                    expected = json.load(stream)
        new_pointer = {"version": version, "published_at": published_at_value}
        if hasattr(self.storage, "compare_and_swap_json"):
            swapped = self.storage.compare_and_swap_json(active_rel_path, expected, new_pointer)
        else:
            swapped = False
        if not swapped:
            raise RuntimeError("Active pointer changed concurrently; publish aborted")

    def activate_version(self, version: str) -> StructuralSnapshot:
        """Rota/roll-forward do ponteiro para uma versão existente."""
        snapshot = self.load_snapshot(version)
        if snapshot is None:
            raise ValueError(f"Version {version} not found")
        self.save_active(snapshot, published=False)
        return snapshot

    def publish(self, structural_snapshot: StructuralSnapshot, semantic_data: Optional[dict] = None) -> Dict:
        """Publica um snapshot novo.

        Fluxo:
        1. Verificar se ja existe ativo com mesma versão -> sem sobrescrever
        2. Salvar como novo snapshot imutável
        3. Atualizar ponteiro active.json para a nova versão
        4. Retornar relatório do sync
        """
        # Verificar se a versão já está ativa
        active_rel = os.path.join(self.namespace, "active.json")
        active_file = os.path.join(self.storage.base_dir, active_rel)
        baseline_pointer = None
        if os.path.exists(active_file):
            with open(active_file, encoding="utf-8") as stream:
                baseline_pointer = json.load(stream)
        current_active = self.load_active()
        if current_active and current_active.version == structural_snapshot.version:
            # Já está ativa; não sobrescrever
            return {
                "status": "no_changes",
                "baseline": current_active.version,
                "candidate": structural_snapshot.version,
                "added": [],
                "changed": {},
                "removed": [],
                "unchanged": list(current_active.objects.keys()),
                "failed": {},
                "override_conflicts": [],
            }

        # Calcular diff vs baseline
        if current_active:
            diff = diff_structural(current_active, structural_snapshot)
        else:
            # First sync ever - all candidate objects are "added"
            diff = {
                "status": "published",
                "added": list(structural_snapshot.objects.keys()),
                "changed": {},
                "removed": [],
                "unchanged": [],
                "failed": {},
            }

        semantic_changed = False
        if semantic_data is not None and current_active is not None:
            semantic_changed = semantic_data != self.load_semantic(current_active.version)
            if diff["status"] == "no_changes" and semantic_changed:
                # Publishing enrichment for an already-published structure is
                # a new immutable snapshot even though its structural diff is empty.
                diff["status"] = "published"

        conflicts = self._check_override_conflicts(structural_snapshot)
        # Relatório; a policy de gating permanece em aberto, então reportamos
        # conflitos mas não bloqueamos publicação aqui.
        report: Dict = {
            "status": diff["status"],
            "baseline": current_active.version if current_active else None,
            "candidate": structural_snapshot.version,
            "added": diff.get("added", []),
            "changed": diff.get("changed", {}),
            "removed": diff.get("removed", []),
            "unchanged": diff.get("unchanged", []),
            "failed": diff.get("failed", {}),
            "override_conflicts": conflicts,
        }

        # Se status for publishable, salvar
        if diff["status"] == "published":
            self.save_active(structural_snapshot, published=True, expected_pointer=baseline_pointer,
                             semantic_data=semantic_data)

        return report

    def _check_override_conflicts(
        self, structural_snapshot
    ) -> list:
        """Verifica se algum override humano tem conflito com o novo snapshot."""
        conflicts: List[dict] = []
        overrides_data = self.load_overrides()
        if not overrides_data:
            return conflicts
        relationships = overrides_data["relationships"]
        object_overrides = overrides_data.get("objects", {})
        for object_key, override in object_overrides.items():
            obj = structural_snapshot.objects.get(object_key)
            if obj is None:
                conflicts.append({"override_id": object_key,
                                  "problem": f"object '{object_key}' not found in snapshot"})
                continue
            columns = getattr(obj, "columns", {})
            for field, column in (("time_column", override.get("time_column")),):
                if column and column not in columns:
                    conflicts.append({"override_id": object_key,
                                      "problem": f"{field} '{column}' not found in {object_key}"})
            for column in override.get("grain", []):
                if column not in columns:
                    conflicts.append({"override_id": object_key,
                                      "problem": f"grain column '{column}' not found in {object_key}"})
            for column, column_override in override.get("columns", {}).items():
                if column not in columns:
                    conflicts.append({"override_id": object_key,
                                      "problem": f"column override '{column}' not found in {object_key}"})
                    continue
                formula = column_override.get("formula", {})
                for ref in formula.get("recompute_from", []):
                    if ref not in columns:
                        conflicts.append({"override_id": object_key,
                                          "problem": f"formula column '{ref}' not found in {object_key}"})
        for rel in relationships:
            source_key = rel.get("source", "")
            target_key = rel.get("target", "")

            source_exists = source_key in structural_snapshot.objects if structural_snapshot.objects else False
            target_exists = target_key in structural_snapshot.objects if structural_snapshot.objects else False

            if source_exists:
                source_obj = structural_snapshot.objects.get(source_key)
                if hasattr(source_obj, 'columns'):
                    for col in rel.get("source_columns", []):
                        if col not in source_obj.columns:
                            conflicts.append({
                                "override_id": rel.get("id", ""),
                                "problem": f"override '{rel.get('id', '')}': source column '{col}' not found in {source_key}",
                            })
            if target_exists:
                target_obj = structural_snapshot.objects[target_key]
                for col in rel.get("target_columns", []):
                    if col not in target_obj.columns:
                        conflicts.append({"override_id": rel.get("id", ""),
                                          "problem": f"target column '{col}' not found in {target_key}"})
            if not target_exists:
                conflicts.append({
                    "override_id": rel.get("id", ""),
                    "problem": f"target key '{target_key}' not found in snapshot",
                })
            if not source_exists:
                conflicts.append({
                    "override_id": rel.get("id", ""),
                    "problem": f"source key '{source_key}' not found in snapshot",
                })

        return conflicts

    def load_overrides(self) -> dict:
        """Load canonical namespaced YAML overrides; absence is distinct from corruption."""
        path = self.overrides_path
        if not os.path.exists(path):
            return {"schema_version": 1, "relationships": []}
        import yaml
        with open(path, encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
        self.validate_overrides(data)
        return data

    @staticmethod
    def validate_overrides(data: dict) -> None:
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data.get("schema_version") != 1):
            raise ValueError("Overrides require schema_version: 1")
        rels = data.get("relationships")
        if not isinstance(rels, list):
            raise ValueError("Overrides relationships must be a list")
        objects = data.get("objects", {})
        entities = data.get("entities", {})
        if not isinstance(objects, dict) or not isinstance(entities, dict):
            raise ValueError("Overrides objects/entities must be mappings")
        objects = {**objects, **entities}
        column_roles = {"dimension", "additive_measure", "non_additive_measure", "date", "id"}
        aggregations = {"additive", "ratio_of_sums", "non_additive"}
        relationship_types = {"join", "temporal", "lineage", "forbidden"}

        def string_list(value, label, allow_empty=True):
            if (not isinstance(value, list)
                    or (not allow_empty and not value)
                    or not all(isinstance(item, str) and item.strip() for item in value)):
                raise ValueError(f"{label} must be a list of non-empty strings")

        for object_key, override in objects.items():
            if not isinstance(object_key, str) or not object_key.strip() or not isinstance(override, dict):
                raise ValueError("Each object override requires a non-empty key and mapping")
            for field in ("role", "family", "time_column"):
                if field in override and (not isinstance(override[field], str) or not override[field].strip()):
                    raise ValueError(f"Object override {field} must be a non-empty string")
            if "grain" in override:
                string_list(override["grain"], "Object override grain", allow_empty=False)
            if "limitations" in override:
                string_list(override["limitations"], "Object override limitations")
            columns = override.get("columns", {})
            if not isinstance(columns, dict):
                raise ValueError("Object override columns must be a mapping")
            for column_name, column_override in columns.items():
                if not isinstance(column_name, str) or not column_name.strip() or not isinstance(column_override, dict):
                    raise ValueError("Each column override requires a non-empty name and mapping")
                if "role" in column_override and (not isinstance(column_override["role"], str)
                                                    or column_override["role"] not in column_roles):
                    raise ValueError(f"Invalid column override role for {column_name}")
                if "family" in column_override and (not isinstance(column_override["family"], str)
                                                     or not column_override["family"].strip()):
                    raise ValueError(f"Column override family for {column_name} must be a non-empty string")
                if "limitations" in column_override:
                    string_list(column_override["limitations"], f"Column override {column_name} limitations")
                if "formula" in column_override:
                    formula = column_override["formula"]
                    if not isinstance(formula, dict):
                        raise ValueError(f"Column override formula for {column_name} must be a mapping")
                    if "expression" in formula and (not isinstance(formula["expression"], str)
                                                      or not formula["expression"].strip()):
                        raise ValueError(f"Formula expression for {column_name} must be a non-empty string")
                    if "recompute_from" in formula:
                        string_list(formula["recompute_from"], f"Formula recompute_from for {column_name}", allow_empty=False)
                    if "aggregation" in formula and (not isinstance(formula["aggregation"], str)
                                                       or formula["aggregation"] not in aggregations):
                        raise ValueError(f"Invalid formula aggregation for {column_name}")
                    if not (formula.get("expression") or formula.get("recompute_from")):
                        raise ValueError(f"Formula for {column_name} requires expression or recompute_from")
        seen = set()
        for rel in rels:
            if not isinstance(rel, dict):
                raise ValueError("Each relationship override must be a mapping")
            for field in ("id", "source", "target"):
                if not isinstance(rel.get(field), str) or not rel[field].strip():
                    raise ValueError(f"Override requires non-empty {field}")
            if rel["id"] in seen:
                raise ValueError(f"Duplicate override id: {rel['id']}")
            seen.add(rel["id"])
            if rel.get("type") not in relationship_types:
                raise ValueError(f"Override {rel['id']} requires a valid relationship type")
            if "reason" in rel and (not isinstance(rel["reason"], str) or not rel["reason"].strip()):
                raise ValueError(f"Override {rel['id']} reason must be a non-empty string")
            if rel["type"] == "forbidden" and not rel.get("reason", "").strip():
                raise ValueError(f"Forbidden override {rel['id']} requires a reason")
            for field in ("source_columns", "target_columns"):
                if field not in rel:
                    raise ValueError(f"Override {rel['id']} requires {field}")
                string_list(rel[field], f"Override {field}")

    def save_overrides(self, data: dict) -> None:
        self.validate_overrides(data)
        import yaml
        os.makedirs(os.path.dirname(self.overrides_path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".overrides-", dir=os.path.dirname(self.overrides_path), text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                yaml.safe_dump(data, stream, allow_unicode=True, sort_keys=False)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(tmp, self.overrides_path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
