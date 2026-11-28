from __future__ import annotations

import json
import os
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


class StorageProtocol:
    """Protocolo mínimo de storage para o registry.

    Implementação concreta: LocalStorage (filesystem).
    Apenas leitura no runtime; escrita somente na publicação.
    """

    def __init__(self, base_dir: str = "~/.semantic_layer"):
        import os
        self.base_dir = os.path.expanduser(base_dir)
        os.makedirs(self.base_dir, exist_ok=True)

    def read_json(self, filename: str) -> dict:
        path = os.path.join(self.base_dir, filename)
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            return {}

    def write_json(self, filename: str, data: dict) -> None:
        path = os.path.join(self.base_dir, filename)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)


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
        self._root = os.path.join(storage.base_dir, namespace)
        os.makedirs(self._root, exist_ok=True)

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
        data = self.storage.read_json(os.path.join(self.namespace, "active.json"))
        if not data or "version" not in data:
            return None
        version = data["version"]
        return self.load_snapshot(version)

    def load_snapshot(self, version: str) -> Optional[StructuralSnapshot]:
        """Carrega um snapshot específico por versão (imutável)."""
        snap_path = os.path.join(self.snapshots_dir, version, "structural.json")
        data = self.storage.read_json(snap_path)
        if not data:
            return None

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
                fingerprint=obj_data["fingerprint"],
                discovered_at=obj_data.get("discovered_at", ""),
            )

        return StructuralSnapshot(
            version=data.get("version", ""),
            published_at=data.get("published_at"),
            objects=objects,
            discovered_order=tuple(data.get("discovered_order", [])),
        )

    def save_active(self, snapshot: StructuralSnapshot, published: bool = False) -> None:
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
            if os.path.exists(snap_path):
                raise ValueError(f"Snapshot version '{version}' already exists. Cannot overwrite immutable snapshot.")

            os.makedirs(snap_dir, exist_ok=True)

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
                self.storage.write_json(snap_path, structural_data)
            except Exception:
                # Falha ao salvar snapshot -> não atualiza ponteiro ativo
                raise

        # 2. Salvar active.json (ponteiro) APENAS se snapshot persistiu
        # Usa storage.write_json para consistência com load_active e atomicidade
        active_rel_path = os.path.join(self.namespace, "active.json")
        active_file = os.path.join(self.storage.base_dir, active_rel_path)
        os.makedirs(os.path.dirname(active_file), exist_ok=True)
        # Write atomically: temp file + os.replace
        tmp_path = active_file + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(
                {"version": version, "published_at": published_at_value},
                f, indent=2, ensure_ascii=False,
            )
        os.replace(tmp_path, active_file)

    def activate_version(self, version: str) -> StructuralSnapshot:
        """Rota/roll-forward do ponteiro para uma versão existente."""
        snapshot = self.load_snapshot(version)
        if snapshot is None:
            raise ValueError(f"Version {version} not found")
        self.save_active(snapshot, published=False)
        return snapshot

    def publish(self, structural_snapshot: StructuralSnapshot) -> Dict:
        """Publica um snapshot novo.

        Fluxo:
        1. Verificar se ja existe ativo com mesma versão -> sem sobrescrever
        2. Salvar como novo snapshot imutável
        3. Atualizar ponteiro active.json para a nova versão
        4. Retornar relatório do sync
        """
        # Verificar se a versão já está ativa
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

        # Relatório
        report: Dict = {
            "status": diff["status"],
            "baseline": current_active.version if current_active else None,
            "candidate": structural_snapshot.version,
            "added": diff.get("added", []),
            "changed": diff.get("changed", {}),
            "removed": diff.get("removed", []),
            "unchanged": diff.get("unchanged", []),
            "failed": diff.get("failed", {}),
            "override_conflicts": [],
        }

        # Se status for publishable, salvar
        if diff["status"] == "published":
            self.save_active(structural_snapshot, published=True)

        return report

    def _check_override_conflicts(
        self, structural_snapshot
    ) -> list:
        """Verifica se algum override humano tem conflito com o novo snapshot."""
        conflicts: List[dict] = []
        # Simplified check - verify relationships override source/target exist
        try:
            overrides_data = self.storage.read_json("overrides/overrides.yaml")
        except Exception:
            return conflicts

        if not overrides_data:
            return conflicts

        # Try to parse relationships
        relationships = overrides_data.get("relationships", [])
        for rel in relationships:
            source_key = rel.get("source", "")
            target_key = rel.get("target", "")

            source_exists = source_key in structural_snapshot.objects if structural_snapshot.objects else False
            target_exists = target_key in structural_snapshot.objects if structural_snapshot.objects else False

            if source_exists and target_exists:
                # Verificar colunas source
                source_obj = structural_snapshot.objects.get(source_key)
                if hasattr(source_obj, 'columns'):
                    for col in rel.get("source_columns", []):
                        if col not in source_obj.columns:
                            conflicts.append({
                                "override_id": rel.get("id", ""),
                                "problem": f"override '{rel.get('id', '')}': source column '{col}' not found in {source_key}",
                            })
            elif source_exists:
                conflicts.append({
                    "override_id": rel.get("id", ""),
                    "problem": f"target key '{target_key}' not found in snapshot",
                })
            elif target_exists:
                conflicts.append({
                    "override_id": rel.get("id", ""),
                    "problem": f"source key '{source_key}' not found in snapshot",
                })

        return conflicts
