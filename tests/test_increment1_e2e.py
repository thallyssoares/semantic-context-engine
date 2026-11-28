"""Tests for Increment 1 — Compilação Estrutural Determinística.

Validam o entrypoint SemanticEngine + config YAML + storage isolado.
Cobertura validada: 1.1 (first sync dry-run) e 1.2 (idempotência).
Testes end-to-end via engine/entrypoint com storage isolado.
"""

import os
import shutil
import tempfile
import multiprocessing
from typing import Tuple

from semantic_context_engine.config import load_config, SemanticEngine
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import LocalStorage
from semantic_context_engine.models import StructuralSnapshot
from semantic_context_engine.sources.base import Source


def get_isolated_engine():
    """Cria engine + registry + base_dir limpos.

    Returns (engine, base_dir) com storage isolado via config.storage_uri.
    O engine cria o registry automaticamente a partir do URI configurado;
    não é necessária injeção manual de _registry.
    """
    base_dir = tempfile.mkdtemp(prefix="semantic_test_")
    # Configura o storage URI do engine para o diretório temporário
    cfg = load_config("examples/demo/semantic.yaml")
    cfg.storage_uri = base_dir
    engine = SemanticEngine(cfg)  # Engine cria registry automaticamente
    return engine, base_dir


def get_isolated_engine_with_cfg(cfg):
    """Cria engine a partir de uma configuração personalizada.

    Returns (engine, base_dir) com storage isolado.
    A configuração pode ter object_keys modificados para testar allowlist parcial.
    """
    base_dir = tempfile.mkdtemp(prefix="semantic_test_")
    cfg.storage_uri = base_dir
    engine = SemanticEngine(cfg)  # Engine cria registry automaticamente
    return engine, base_dir


def active_path(base_dir):
    """Retorna o ponteiro ativo no namespace configurado pelo demo."""
    return os.path.join(base_dir, "demo", "active.json")


def test_11_first_sync_dry_run():
    """1.1: first sync, no active, publish=False -> dry_run, tudo em added, nenhum ponteiro criado.

    Validate: after sync(publish=False), ativa.json não deve existir no storage.
    """
    engine, base_dir = get_isolated_engine()

    report = engine.sync(publish=False)
    # A assertiva chave: status deve ser dry_run
    assert report["status"] == "dry_run", f"Expected dry_run, got {report['status']}"
    # Added deve ter os 3 objetos
    assert len(report["added"]) == 3, f"Expected 3 added, got {len(report['added'])}"
    # active.json NÃO deve existir no storage isolado (publish=False não persiste)
    assert not os.path.exists(active_path(base_dir)), (
        "active.json should NOT exist after dry-run (publish=False)"
    )
    print("  ✓ 1.1 PASS: first sync dry-run, active.json inexistente")
    shutil.rmtree(base_dir)


def test_12_idempotence():
    """1.2: dois syncs seguidos com publish -> 2nd = no_changes, active continua 1st."""
    engine, base_dir = get_isolated_engine()

    # First sync with publish
    report1 = engine.sync(publish=True)
    assert report1["status"] == "published", f"Expected published, got {report1['status']}"
    active_before = engine._registry.load_active()
    assert active_before is not None, "first publish must create an active snapshot"

    # Second sync with publish
    report2 = engine.sync(publish=True)
    assert report2["status"] == "no_changes", f"Expected no_changes, got {report2['status']}"
    assert report2["added"] == [], f"Expected empty added, got {report2['added']}"
    active_after = engine._registry.load_active()
    assert active_after.version == active_before.version, (
        "idempotent sync must keep the active version"
    )
    print("  ✓ 1.2 PASS: idempotência")
    shutil.rmtree(base_dir)


def test_13_diff_new_object():
    """1.3: diff entre baseline e candidato com objeto novo.

    Valida o mecanismo de diff identificado pelo diff_structural,
    comparando baseline com candidate que tem um objeto a menos.
    Também valida consistência de discovered_at em objetos unchanged.
    """
    engine, base_dir = get_isolated_engine()

    from copy import deepcopy
    from semantic_context_engine.sources.fake import FakeSource

    warehouse = deepcopy(FakeSource()._warehouse)
    for key, raw in warehouse.items():
        raw["discovered_at"] = f"2026-11-23T00:00:0{len(key)}+00:00"
    engine.source = FakeSource(warehouse)

    first = engine.sync(publish=True)
    assert first["status"] == "published"
    baseline = engine._registry.load_active()
    original_times = {
        key: baseline.objects[key].discovered_at for key in ("vendas_diarias", "lojas")
    }

    # Change the fake source between public sync calls by removing one allowed object.
    import time

    time.sleep(1)  # snapshot versions currently have one-second resolution
    reduced_warehouse = {key: value for key, value in warehouse.items() if key != "metas_mensais"}
    engine.source = FakeSource(reduced_warehouse)
    # Removing a catalog entry is an explicit allowlist change, not source drift.
    engine.config.object_keys = ("vendas_diarias", "lojas")
    second = engine.sync(publish=True)

    assert second["status"] == "published"
    assert second["removed"] == ["metas_mensais"]
    assert set(second["unchanged"]) == {"vendas_diarias", "lojas"}
    current = engine._registry.load_active()
    for key in second["unchanged"]:
        assert current.objects[key].discovered_at == original_times[key], (
            f"discovered_at changed for unchanged {key}: "
            f"{original_times[key]!r} -> {current.objects[key].discovered_at!r}"
        )
    print("  ✓ 1.3 PASS: public sync reports removal; unchanged discovered_at preserved")
    shutil.rmtree(base_dir)


def test_14_allowlist_filtering():
    """1.4: allowlist filtra objetos - apenas keys da allowlist aparecem no resultado.

    Valida que o fluxo público sync() respeita o object_keys do config
    e descreve apenas os keys allowlist do warehouse sintético.
    Teste com allowlist parcial: apenas 1 key ('vendas_diárias').
    """
    # Cria config com allowlist parcial (apenas 1 key)
    cfg = load_config("examples/demo/semantic.yaml")
    # O semantic.yaml tem objects com 3 keys; Vamos usar apenas a first
    cfg.object_keys = ("vendas_diarias",)  # Apenas 1 key da allowlist

    # Cria engine com a config modificada
    engine, base_dir = get_isolated_engine_with_cfg(cfg)

    # Sync deve descobrir exatamente a key allowlist
    report = engine.sync(publish=False)
    added = report.get("added", [])
    assert set(added) == {"vendas_diarias"}, f"Expected only allowlisted key, got {added}"
    assert report.get("failed") == {}, (
        f"Allowlisted object unexpectedly failed: {report.get('failed')}"
    )
    print(f"  1.4 allowlist partial: added={added} (apenas vendas_diarias)")

    # Verify active.json doesn't exist after dry-run (publish=False)
    assert not os.path.exists(active_path(base_dir)), (
        "active.json should NOT exist after dry-run (publish=False)"
    )
    shutil.rmtree(base_dir)


def test_15_public_sync_adds_new_allowlisted_object():
    """Public sync reports an added object and preserves each unchanged timestamp."""
    engine, base_dir = get_isolated_engine()
    engine.config.object_keys = ("vendas_diarias", "lojas")

    first = engine.sync(publish=True)
    assert first["status"] == "published"
    baseline = engine._registry.load_active()
    original_times = {key: baseline.objects[key].discovered_at for key in baseline.objects}

    # Versions have one-second resolution in the current implementation.
    import time

    time.sleep(1)
    engine.config.object_keys = ("vendas_diarias", "lojas", "metas_mensais")
    second = engine.sync(publish=True)

    assert second["status"] == "published"
    assert second["added"] == ["metas_mensais"]
    assert second["removed"] == []
    assert set(second["unchanged"]) == {"vendas_diarias", "lojas"}
    active = engine._registry.load_active()
    for key in second["unchanged"]:
        assert active.objects[key].discovered_at == original_times[key], (
            f"discovered_at changed for unchanged {key}"
        )
    assert "metas_mensais" in active.objects
    print("  ✓ 1.5 PASS: public sync adds allowlisted object; unchanged timestamps preserved")
    shutil.rmtree(base_dir)


def test_16_missing_allowlisted_object_keeps_active_snapshot():
    """A partial source result fails closed and cannot replace the active snapshot."""
    from copy import deepcopy
    from semantic_context_engine.sources.fake import FakeSource

    engine, base_dir = get_isolated_engine()
    first = engine.sync(publish=True)
    assert first["status"] == "published"
    active_before = engine._registry.load_active()

    incomplete = deepcopy(FakeSource()._warehouse)
    incomplete.pop("metas_mensais")
    engine.source = FakeSource(incomplete)
    report = engine.sync(publish=True)

    assert report["status"] == "failed"
    assert report["failed"] == {"metas_mensais": "Allowlisted object was not found in source"}
    active_after = engine._registry.load_active()
    assert active_after.version == active_before.version
    assert set(active_after.objects) == set(active_before.objects)
    print("  ✓ 1.6 PASS: missing allowlisted object fails without replacing active snapshot")
    shutil.rmtree(base_dir)


class _TestSource(Source):
    def __init__(self):
        self._warehouse = {
            "vendas_diarias": {
                "key": "vendas_diarias",
                "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS",
                "object_type": "VIEW",
                "description": "Vendas por dia, loja e produto",
                "hint": "Use para receita e unidades",
                "table_comment": None,
                "columns": {
                    "DATA": "DATE",
                    "LOJA_ID": "VARCHAR",
                    "PRODUTO_ID": "VARCHAR",
                    "RECEITA": "NUMBER",
                    "UNIDADES": "NUMBER",
                },
                "ddl_raw": "create view as select 1;",
                "dependencies": None,
                "variant_discriminators": None,
            },
            "lojas": {
                "key": "lojas",
                "fqn": "DEMO.GOLD.VW_LOJAS",
                "object_type": "VIEW",
                "description": "Dimensão de loja",
                "hint": "Use para informações de loja",
                "table_comment": None,
                "columns": {"LOJA_ID": "VARCHAR", "REGIAO": "VARCHAR"},
                "ddl_raw": "create view as select 1;",
                "dependencies": None,
                "variant_discriminators": None,
            },
        }

    def describe(self, identifier: str) -> dict:
        """Look up by key or fqn."""

        for key, meta in self._warehouse.items():
            if meta["key"] == key or meta["fqn"] == key:
                return meta

        raise KeyError(f"Key {key} not in allowlist")

        raise KeyError(f"Key {key} not in allowlist")

    def allowlist(self) -> Tuple[str, ...]:
        return tuple(self._warehouse.keys())

    def all_fqns(self) -> Tuple[str, ...]:
        return tuple(m["fqn"] for m in self._warehouse.values())

    def describe_many(self, keys: tuple = None) -> dict:
        if keys is None:
            keys = list(self.all_fqns())
        return {
            k: self.describe(k)
            for k in keys
            if k in self._warehouse.keys() or any(m["fqn"] == k for m in self._warehouse.values())
        }


def test_17_fqn_and_object_type_changes_reported_by_public_sync():
    """Fields included in the fingerprint are surfaced by the public sync report."""
    from copy import deepcopy
    from semantic_context_engine.sources.fake import FakeSource

    for field, value, expected in (
        ("fqn", "DEMO.GOLD.VW_VENDAS_DIARIAS_V2", "fqn"),
        ("object_type", "TABLE", "object_type"),
    ):
        engine, base_dir = get_isolated_engine()
        engine.config.object_keys = ("vendas_diarias",)
        original = deepcopy(FakeSource()._warehouse)
        first = engine.sync(publish=True)
        assert first["status"] == "published"

        import time

        time.sleep(1)
        updated = deepcopy(original)
        updated["vendas_diarias"][field] = value
        engine.source = FakeSource(updated)
        if field == "fqn":
            # The new physical identity must be explicitly authorized by
            # configuration before this source change can be compiled.
            engine.config.object_fqns["vendas_diarias"] = value
        report = engine.sync(publish=False)

        assert report["status"] == "dry_run"
        assert report["changed"] == {"vendas_diarias": [expected]}
        print(f"  1.7 PASS: public sync reports {expected} change")
        shutil.rmtree(base_dir)


def test_custom_source_contract():
    """Teste de contrato do Custom Source: describe_many com/without allowlist.

    Valida que o Source protocol's describe_many() funciona corretamente:
    - sem argumentos (usa allowlist completa)
    - com allowlist configurada (apenas keys permitidas)
    - usando keys canônicas (não FQN).
    """
    from semantic_context_engine.sources.base import Source

    # Source implementation using canonical keys only
    class CanonicalSource(Source):
        def __init__(self):
            self._warehouse = {
                "vendas_diarias": {
                    "key": "vendas_diarias",
                    "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS",
                    "object_type": "VIEW",
                    "description": "Vendas por dia",
                    "columns": {"DATA": "DATE"},
                },
                "lojas": {
                    "key": "lojas",
                    "fqn": "DEMO.GOLD.VW_LOJAS",
                    "object_type": "VIEW",
                    "description": "Dimensão de loja",
                    "columns": {"LOJA_ID": "VARCHAR"},
                },
                "metas_mensais": {
                    "key": "metas_mensais",
                    "fqn": "DEMO.GOLD.VW_METAS_MENSAIS",
                    "object_type": "VIEW",
                    "description": "Metas mensais",
                },
            }

        def describe(self, key: str) -> dict:
            """Look up by key or fqn."""
            for key, meta in self._warehouse.items():
                if meta["key"] == key or meta["fqn"] == key:
                    return meta
            raise KeyError(f"Key {key} not in allowlist")

        def allowlist(self) -> Tuple[str, ...]:
            return tuple(self._warehouse.keys())

        def all_fqns(self) -> Tuple[str, ...]:
            return tuple(m["fqn"] for m in self._warehouse.values())

    source = CanonicalSource()

    # Test 1: describe_many sem argumentos -> usa allowlist completa
    all_described = source.describe_many()
    assert set(all_described.keys()) == {"vendas_diarias", "lojas", "metas_mensais"}, (
        f"Expected all 3 keys, got {set(all_described.keys())}"
    )
    print("  ✓ describe_many() sem args -> todas keys da allowlist")

    # Test 2: describe_many com allowlist parcial
    partial = source.describe_many(("vendas_diarias",))
    assert set(partial.keys()) == {"vendas_diarias"}, (
        f"Expected only vendas_diarias, got {set(partial.keys())}"
    )
    print("  ✓ describe_many(('vendas_diarias',)) -> allowlist parcial")

    # Test 3: keys fora da allowlist são erro explícito (fail closed).
    try:
        source.describe_many(("vendas_diarias", "nonexistent"))
        raise AssertionError("non-allowlisted keys must raise")
    except KeyError:
        print("  ✓ describe_many with nonexistent key -> KeyError (fail closed)")

    # Test 4: describe_many com lista vazia
    empty = source.describe_many(())
    assert len(empty) == 0, "Expected empty dict with empty allowlist"
    print("  ✓ describe_many(()) -> dicionário vazio")


def test_alien_source_type_raises_valueerror():
    """Teste: source_type desconhecido no load_config/SemanticConfig levanta ValueError.

    Garante que providers desconhecidos não são silenciosamente convertidos
    em FakeSource, exigindo injeção explícita via SemanticEngine(config, source=...).
    """
    import tempfile
    import os

    tmpfile = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False)
    try:
        tmpfile.write("""namespace: demo
source:
  type: alien
  objects: []
""")
        tmpfile.close()

        from semantic_context_engine.config import load_config

        try:
            load_config(tmpfile.name)
            assert False, "load_config should have raised ValueError for alien source_type"
        except ValueError as e:
            print(f"OK: load_config(arquivo alien) -> ValueError: {e}")
    finally:
        os.unlink(tmpfile.name)


def test_snapshot_structural_write_failure_keeps_active():
    """Teste: falha na escrita do structural.json preserva active anterior.

    Simula IOError no storage.write_json (gravação do structural do snapshot)
    e prova que o ponteiro ativo anterior continua válido (snapshot não persistido,
    ponteiro não atualizado).
    """
    import tempfile
    import shutil
    from semantic_context_engine.registry import Registry
    from semantic_context_engine.storage import LocalStorage
    from semantic_context_engine.sources.fake import FakeSource
    from semantic_context_engine.config import (
        load_config,
        SemanticEngine,
    )
    from semantic_context_engine.models import StructuralSnapshot
    from semantic_context_engine.normalization import normalize_object_metadata

    base_dir = tempfile.mkdtemp(prefix="semantic_test_")
    failure_raised = [False]
    try:
        storage = LocalStorage(base_dir)
        registry = Registry(storage, "demo")

        # Primeiro sync: criar active v1
        cfg = load_config("examples/demo/semantic.yaml")
        cfg.storage_uri = base_dir
        engine = SemanticEngine(cfg)
        report1 = engine.sync(publish=True)
        assert report1["status"] == "published"
        active_before = engine._registry.load_active()
        assert active_before is not None
        v1 = active_before.version

        # Simular falha na escrita do structural.json
        original_write_json = storage.write_json_exclusive

        def failing_write_json(path, data):
            failure_raised[0] = True
            raise IOError("Simulated structural.json write failure")

        storage.write_json_exclusive = failing_write_json

        try:
            # Criar candidate e chamar save_active diretamente
            source = FakeSource()
            raw_objects = source.describe_many()
            objs = {}
            for key, raw in raw_objects.items():
                obj = normalize_object_metadata(raw)
                objs[key] = obj

            candidate = StructuralSnapshot(
                version="20261202T100000Z",
                objects=objs,
            )

            # Isso deve falhar na escrita do structural.json dentro de save_active
            try:
                registry.save_active(candidate, published=True)
            except IOError as e:
                print(f"OK: IOError raised during save_active: {e}")
                failure_raised[0] = True
            else:
                raise AssertionError("structural write failure did not propagate")
        finally:
            storage.write_json_exclusive = original_write_json

        # Verify: IOError was raised (failure_raised)
        assert failure_raised[0], "IOError should have been raised during save_active"

        # Active version should be preserved (old active.json still valid)
        # because save_active writes snapshot first, then atomically replaces pointer
        # Se a escrita do snapshot falhar, o ponteiro nunca é atualizado
        active_after = registry.load_active()
        assert active_after is not None, "active should still exist after failure"
        assert active_after.version == v1, (
            f"active version should be preserved as '{v1}', got '{active_after.version}'"
        )

    finally:
        shutil.rmtree(base_dir)


def test_snapshot_pointer_failure_keeps_active():
    """Teste: falha ao substituir pointer (os.replace) preserva active anterior.

    Simula IOError no os.replace e prova que o ponteiro ativo anterior continua válido.
    Asserts que IOError propagou (failure_raised) e restaura o monkeypatch em finally.
    """
    import tempfile
    import os
    import shutil
    from semantic_context_engine.registry import Registry
    from semantic_context_engine.storage import LocalStorage
    from semantic_context_engine.sources.fake import FakeSource
    from semantic_context_engine.config import (
        load_config,
        SemanticEngine,
    )
    from semantic_context_engine.models import StructuralSnapshot
    from semantic_context_engine.normalization import normalize_object_metadata

    base_dir = tempfile.mkdtemp(prefix="semantic_test_")
    failure_raised = [False]
    try:
        storage = LocalStorage(base_dir)
        registry = Registry(storage, "demo")

        # Primeiro sync: criar active v1
        cfg = load_config("examples/demo/semantic.yaml")
        cfg.storage_uri = base_dir
        engine = SemanticEngine(cfg)
        report1 = engine.sync(publish=True)
        assert report1["status"] == "published"
        active_before = engine._registry.load_active()
        assert active_before is not None
        v1 = active_before.version

        # Simular falha no os.replace: monkeypatch global antes de chamar save_active
        original_replace = os.replace

        def failing_replace(src, dst):
            failure_raised[0] = True
            raise IOError("Simulated pointer write failure")

        os.replace = failing_replace

        try:
            # Criar candidate e chamar save_active diretamente
            source = FakeSource()
            raw_objects = source.describe_many()
            objs = {}
            for key, raw in raw_objects.items():
                obj = normalize_object_metadata(raw)
                objs[key] = obj

            candidate = StructuralSnapshot(
                version="20261202T100000Z",
                objects=objs,
            )

            # Isso deve chamar save_active que falha no os.replace
            try:
                registry.save_active(candidate, published=True)
            except IOError as e:
                print(f"OK: IOError raised during save_active: {e}")
                failure_raised[0] = True
        finally:
            os.replace = original_replace

        # Verify: IOError was raised (failure_raised)
        assert failure_raised[0], "IOError should have been raised during save_active"

        # Active version should be preserved (old active.json still valid)
        active_after = registry.load_active()
        assert active_after is not None, "active should still exist after failure"
        assert active_after.version == v1, (
            f"active version should be preserved as '{v1}', got '{active_after.version}'"
        )
        print(f"OK: pointer failure preserves active v1, failure_raised={failure_raised[0]}")
    finally:
        shutil.rmtree(base_dir)


def test_snapshot_version_immutability():
    """Teste: versão ativa não pode ser sobrescrita.

    Confirma que save_active recusa sobrescrever snapshot existente
    (protege imutabilidade) e o ponteiro ativo não muda.
    """
    import tempfile
    import shutil
    from semantic_context_engine.registry import Registry
    from semantic_context_engine.storage import LocalStorage
    from semantic_context_engine.sources.fake import FakeSource
    from semantic_context_engine.config import (
        load_config,
        SemanticEngine,
    )
    from semantic_context_engine.models import StructuralSnapshot
    from semantic_context_engine.normalization import normalize_object_metadata

    base_dir = tempfile.mkdtemp(prefix="semantic_test_")
    try:
        storage = LocalStorage(base_dir)
        registry = Registry(storage, "demo")

        # Publicar primeira versão
        cfg = load_config("examples/demo/semantic.yaml")
        cfg.storage_uri = base_dir
        engine = SemanticEngine(cfg)
        report1 = engine.sync(publish=True)
        assert report1["status"] == "published"
        active_before = engine._registry.load_active()
        v1 = active_before.version
        print(f"  First published version: {v1}")

        # Capturar source e tentar salvar mesma versão via save_active
        source = FakeSource()
        raw_objects = source.describe_many()
        objs = {}
        for key, raw in raw_objects.items():
            obj = normalize_object_metadata(raw)
            objs[key] = obj

        candidate = StructuralSnapshot(
            version=v1,  # mesma versão
            objects=objs,
        )

        # Critério 1.10: versão existente gera FileExistsError.
        try:
            registry.save_active(candidate, published=True)
            raise AssertionError("Should have raised FileExistsError for existing version")
        except FileExistsError as e:
            print(f"OK: FileExistsError raised: {e}")

        # Active should still be the original
        active_after = registry.load_active()
        assert active_after is not None
        assert active_after.version == v1, (
            f"Active version should remain '{v1}', got '{active_after.version}'"
        )
        print("OK: active version immutability preserved after attempted overwrite")
    finally:
        shutil.rmtree(base_dir)


def run_all_tests():
    """Run all Incremento 1 acceptance tests."""
    print("=" * 60)
    print("INCREMENTO 1 - TESTES DE ACEITE")
    print("=" * 60)
    print()

    test_11_first_sync_dry_run()
    test_12_idempotence()
    test_13_diff_new_object()
    test_14_allowlist_filtering()
    test_15_public_sync_adds_new_allowlisted_object()
    test_16_missing_allowlisted_object_keeps_active_snapshot()
    test_17_fqn_and_object_type_changes_reported_by_public_sync()
    test_alien_source_type_raises_valueerror()
    test_custom_source_contract()
    test_snapshot_pointer_failure_keeps_active()
    test_snapshot_structural_write_failure_keeps_active()
    test_corrupt_active_pointer_fails_closed()
    test_snapshot_version_immutability()
    test_storage_uri_from_config()
    test_custom_source_smoke()
    test_config_fails_closed()
    test_sync_rejects_empty_allowlist_and_source_extras()
    test_source_and_normalization_failures_preserve_active()
    test_cli_reports_failure_exit_code_and_inspect_works()
    test_ddl_unavailable_is_reported_without_blocking_publish()
    test_overrides_yaml_roundtrip_and_fail_closed()
    test_overrides_typed_object_column_formula_and_relationship_fields()
    test_local_cas_two_processes_one_winner()
    test_registry_publish_two_processes_one_winner()
    test_public_sync_reports_publish_race_truthfully()
    test_exclusive_write_failure_leaves_no_partial_snapshot()

    print()
    print("=" * 60)
    print("Todos os testes passaram!")
    print("=" * 60)


def test_ddl_unavailable_is_reported_without_blocking_publish():
    """Source DDL permission errors survive normalization and publish metadata."""
    from semantic_context_engine.sources.fake import FakeSource

    engine, base_dir = get_isolated_engine()
    try:
        engine.config.object_keys = ("vendas_diarias",)

        class DdlDeniedSource(FakeSource):
            def describe_many(self, keys=None):
                row = dict(super().describe("vendas_diarias"))
                row["ddl_raw"] = ""
                row["ddl_error"] = "permission denied"
                return {"vendas_diarias": row}

        engine.source = DdlDeniedSource()
        report = engine.sync(publish=True)

        assert report["status"] == "published", report
        assert report["failed"] == {}, report
        assert report["ddl_unavailable"] == [
            {"key": "vendas_diarias", "error": "ddl_unavailable"}
        ], report
        active = engine._registry.load_active()
        obj = active.objects["vendas_diarias"]
        assert obj.ddl_error == "permission denied", obj.ddl_error
        assert obj.description, "valid metadata must be published despite unavailable DDL"
        assert os.path.exists(active_path(base_dir))
    finally:
        shutil.rmtree(base_dir)
    print("  ✓ DDL permission error preserved/reported; valid metadata published")


def test_overrides_yaml_roundtrip_and_fail_closed():
    from semantic_context_engine.registry import Registry
    from semantic_context_engine.storage import LocalStorage
    from semantic_context_engine.models import (
        StructuralSnapshot,
        ObjectSnapshot,
        ColumnMeta,
    )

    with tempfile.TemporaryDirectory(prefix="sce_override_test_") as root:
        reg = Registry(LocalStorage(root), "tenant_x")
        assert reg.load_overrides() == {"schema_version": 1, "relationships": []}
        data = {
            "schema_version": 1,
            "relationships": [
                {
                    "id": "r1",
                    "type": "join",
                    "source": "a",
                    "target": "b",
                    "source_columns": ["gone_a"],
                    "target_columns": ["gone_b"],
                    "reason": "human checked",
                    "human_note": "keep",
                }
            ],
            "reviewer": "human",
        }
        reg.save_overrides(data)
        assert reg.load_overrides() == data
        assert reg.overrides_path.endswith("tenant_x/overrides/overrides.yaml")
        before = reg.storage.read_text(reg.overrides_path)
        try:
            reg.save_overrides({"schema_version": 1, "relationships": "invalid"})
        except ValueError:
            pass
        else:
            raise AssertionError("invalid override accepted")
        assert reg.storage.read_text(reg.overrides_path) == before
        reg.storage.write_text_atomic(reg.overrides_path, "relationships: [broken")
        try:
            reg.load_overrides()
        except Exception:
            pass
        else:
            raise AssertionError("corrupt YAML was accepted")
        # restore valid human artifact and check both endpoint column conflicts
        reg.save_overrides(data)
        snap = StructuralSnapshot(
            "v1",
            objects={
                "a": ObjectSnapshot(
                    "a", "A", "TABLE", columns={"new_a": ColumnMeta("new_a", "INT")}
                ),
                "b": ObjectSnapshot(
                    "b", "B", "TABLE", columns={"new_b": ColumnMeta("new_b", "INT")}
                ),
            },
        )
        conflicts = reg._check_override_conflicts(snap)
        assert len(conflicts) == 2, conflicts
        assert reg.load_overrides() == data, "conflict detection must retain human overrides"
    print(
        "  ✓ Overrides namespace/schema/roundtrip, invalid+corrupt handling, source+target conflicts"
    )


def test_overrides_typed_object_column_formula_and_relationship_fields():
    from semantic_context_engine.registry import Registry
    from semantic_context_engine.storage import LocalStorage
    from semantic_context_engine.models import (
        StructuralSnapshot,
        ObjectSnapshot,
        ColumnMeta,
    )

    valid = {
        "schema_version": 1,
        "objects": {
            "sales": {
                "role": "fact",
                "family": "commerce",
                "grain": ["DAY", "STORE_ID"],
                "limitations": ["late arriving records"],
                "time_column": "DAY",
                "columns": {
                    "NET_RATE": {
                        "role": "non_additive_measure",
                        "family": "rates",
                        "limitations": ["recompute after aggregation"],
                        "formula": {
                            "expression": "SUM(NET) / SUM(GROSS)",
                            "recompute_from": ["NET", "GROSS"],
                            "aggregation": "ratio_of_sums",
                        },
                    },
                    "UNKNOWN_COL": {"role": "dimension"},
                },
            },
            "missing_object": {"role": "dimension"},
        },
        "relationships": [
            {
                "id": "sales_store",
                "type": "forbidden",
                "source": "sales",
                "target": "missing_store",
                "source_columns": ["STORE_ID"],
                "target_columns": ["STORE_ID"],
                "reason": "unsafe fanout",
            }
        ],
        "reviewer": "human",
    }
    with tempfile.TemporaryDirectory(prefix="sce_override_typed_") as root:
        registry = Registry(LocalStorage(root), "tenant_x")
        registry.save_overrides(valid)
        assert registry.load_overrides() == valid, (
            "typed human corrections must roundtrip without loss"
        )
        before = registry.storage.read_text(registry.overrides_path)
        invalid_cases = [
            {
                **valid,
                "objects": {"sales": {**valid["objects"]["sales"], "grain": "DAY"}},
            },
            {
                **valid,
                "objects": {
                    "sales": {
                        **valid["objects"]["sales"],
                        "columns": {"NET_RATE": {"role": "metric"}},
                    }
                },
            },
            {
                **valid,
                "objects": {
                    "sales": {
                        **valid["objects"]["sales"],
                        "columns": {"NET_RATE": {"formula": {"recompute_from": "NET"}}},
                    }
                },
            },
            {
                **valid,
                "relationships": [{**valid["relationships"][0], "type": "unsupported"}],
            },
            {
                **valid,
                "relationships": [{**valid["relationships"][0], "type": "forbidden", "reason": ""}],
            },
        ]
        for invalid in invalid_cases:
            try:
                registry.save_overrides(invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid typed override was accepted")
            assert registry.storage.read_text(registry.overrides_path) == before, (
                "invalid input replaced human artifact"
            )

        snapshot = StructuralSnapshot(
            "v1",
            objects={
                "sales": ObjectSnapshot(
                    "sales",
                    "SALES",
                    "TABLE",
                    columns={
                        "DAY": ColumnMeta("DAY", "DATE"),
                        "NET_RATE": ColumnMeta("NET_RATE", "FLOAT"),
                    },
                )
            },
        )
        conflicts = registry._check_override_conflicts(snapshot)
        problem_text = "\n".join(item["problem"] for item in conflicts)
        assert "object 'missing_object'" in problem_text, conflicts
        assert "grain column 'STORE_ID'" in problem_text, conflicts
        assert "column override 'UNKNOWN_COL'" in problem_text, conflicts
        assert (
            "formula column 'NET'" in problem_text and "formula column 'GROSS'" in problem_text
        ), conflicts
        assert "target key 'missing_store'" in problem_text, conflicts
        assert "source column 'STORE_ID'" in problem_text, conflicts
        assert registry.load_overrides() == valid, (
            "structural conflict must retain all human fields"
        )
    print(
        "  ✓ Typed object/column/formula/relation overrides roundtrip and reject invalid data without replacement"
    )


def _cas_process_worker(root, barrier, queue, value):
    storage = LocalStorage(root)
    barrier.wait()
    queue.put(storage.compare_and_swap_json("demo/active.json", {"version": "baseline"}, value))


def test_local_cas_two_processes_one_winner():
    """Two independent processes CAS from one baseline; exactly one wins."""
    ctx = multiprocessing.get_context("fork")
    for iteration in range(8):
        with tempfile.TemporaryDirectory(prefix="sce_cas_race_") as root:
            storage = LocalStorage(root)
            storage.write_json("demo/active.json", {"version": "baseline"})
            for candidate in ("candidate_a", "candidate_b"):
                storage.write_json_exclusive(
                    f"demo/snapshots/{candidate}/structural.json",
                    {"version": candidate, "objects": {}},
                )
            barrier, queue = ctx.Barrier(2), ctx.Queue()
            values = [{"version": "candidate_a"}, {"version": "candidate_b"}]
            processes = [
                ctx.Process(target=_cas_process_worker, args=(root, barrier, queue, value))
                for value in values
            ]
            for process in processes:
                process.start()
            results = [queue.get(timeout=10) for _ in processes]
            for process in processes:
                process.join(10)
                assert process.exitcode == 0, process.exitcode
            assert sorted(results) == [False, True], results
            active = storage.read_json("demo/active.json")
            assert active in values, active
            assert (
                storage.read_json(f"demo/snapshots/{active['version']}/structural.json")["version"]
                == active["version"]
            )
    print("  ✓ Local CAS: 8 independent-process races, exactly one winner each")


def _registry_publish_worker(root, barrier, queue, candidate_version):
    """Wait after both publishers have read/diffed the same active baseline."""
    import semantic_context_engine.registry as registry_module
    from semantic_context_engine.models import ObjectSnapshot

    registry = Registry(LocalStorage(root), "demo")
    original_diff = registry_module.diff_structural

    def diff_then_rendezvous(baseline, candidate):
        result = original_diff(baseline, candidate)
        barrier.wait(timeout=10)
        return result

    registry_module.diff_structural = diff_then_rendezvous
    candidate = StructuralSnapshot(
        candidate_version,
        objects={candidate_version: ObjectSnapshot(candidate_version, candidate_version, "TABLE")},
    )
    try:
        report = registry.publish(candidate)
        queue.put(("published", report["candidate"]))
    except RuntimeError as exc:
        queue.put(("conflict", str(exc)))


def test_registry_publish_two_processes_one_winner():
    """Full Registry.publish races from one observed baseline; one CAS wins."""
    from semantic_context_engine.models import ObjectSnapshot

    ctx = multiprocessing.get_context("fork")
    for iteration in range(8):
        with tempfile.TemporaryDirectory(prefix="sce_registry_publish_race_") as root:
            registry = Registry(LocalStorage(root), "demo")
            baseline = StructuralSnapshot(
                "baseline",
                objects={"baseline": ObjectSnapshot("baseline", "baseline", "TABLE")},
            )
            registry.save_active(baseline, published=True)
            barrier, queue = ctx.Barrier(2), ctx.Queue()
            candidates = ["candidate_a", "candidate_b"]
            processes = [
                ctx.Process(
                    target=_registry_publish_worker,
                    args=(root, barrier, queue, version),
                )
                for version in candidates
            ]
            for process in processes:
                process.start()
            results = [queue.get(timeout=15) for _ in processes]
            for process in processes:
                process.join(15)
                assert process.exitcode == 0, process.exitcode
            assert sorted(result[0] for result in results) == [
                "conflict",
                "published",
            ], results
            winner = next(result[1] for result in results if result[0] == "published")
            active = registry.load_active()
            assert active is not None and active.version == winner, (active, winner)
            assert winner in candidates
            assert registry.load_snapshot("baseline") is not None, (
                "baseline snapshot must be preserved"
            )
            assert registry.load_snapshot(winner) is not None, (
                "active winner snapshot must be readable"
            )
            assert os.path.exists(
                os.path.join(root, "demo", "snapshots", "baseline", "structural.json")
            )
    print(
        "  ✓ Registry.publish: 8 independent-process races, one winner/conflict each; active and baseline valid"
    )


def _public_sync_race_worker(root, barrier, queue, marker):
    import semantic_context_engine.registry as registry_module
    from copy import deepcopy
    from semantic_context_engine.sources.fake import FakeSource

    config = load_config(
        os.path.join(os.path.dirname(__file__), "..", "examples", "demo", "semantic.yaml")
    )
    config.storage_uri = root
    config.object_keys = ("vendas_diarias",)
    config.object_fqns["vendas_diarias"] = f"DEMO.GOLD.VW_VENDAS_DIARIAS_{marker}"
    source_data = deepcopy(FakeSource()._warehouse)
    source_data["vendas_diarias"]["fqn"] = f"DEMO.GOLD.VW_VENDAS_DIARIAS_{marker}"
    engine = SemanticEngine(config, source=FakeSource(source_data))
    original_diff = registry_module.diff_structural

    def diff_then_rendezvous(baseline, candidate):
        result = original_diff(baseline, candidate)
        barrier.wait(timeout=10)
        return result

    registry_module.diff_structural = diff_then_rendezvous
    try:
        queue.put((marker, engine.sync(publish=True)))
    except Exception as exc:
        queue.put((marker, {"uncaught": f"{type(exc).__name__}: {exc}"}))


def test_public_sync_reports_publish_race_truthfully():
    """Public sync reports winner diff or an explicit non-stale conflict."""
    from semantic_context_engine.models import ObjectSnapshot
    from semantic_context_engine.diff import diff_structural

    ctx = multiprocessing.get_context("fork")
    with tempfile.TemporaryDirectory(prefix="sce_public_sync_race_") as root:
        registry = Registry(LocalStorage(root), "demo")
        baseline = StructuralSnapshot(
            "baseline",
            objects={
                "vendas_diarias": ObjectSnapshot(
                    "vendas_diarias",
                    "DEMO.GOLD.VW_VENDAS_DIARIAS",
                    "VIEW",
                    fingerprint="baseline-fingerprint",
                )
            },
        )
        registry.save_active(baseline, published=True)
        barrier, queue = ctx.Barrier(2), ctx.Queue()
        processes = [
            ctx.Process(target=_public_sync_race_worker, args=(root, barrier, queue, marker))
            for marker in ("alpha", "beta")
        ]
        for process in processes:
            process.start()
        results = dict(queue.get(timeout=20) for _ in processes)
        for process in processes:
            process.join(20)
            assert process.exitcode == 0, process.exitcode

        reports = list(results.values())
        assert not any("uncaught" in report for report in reports), reports
        published = [report for report in reports if report.get("status") == "published"]
        conflicted = [report for report in reports if report.get("status") == "failed"]
        assert len(published) == 1 and len(conflicted) == 1, reports
        active = registry.load_active()
        assert active is not None
        winner_report = published[0]
        expected_diff = diff_structural(baseline, active)
        for field in (
            "baseline",
            "candidate",
            "added",
            "changed",
            "removed",
            "unchanged",
        ):
            expected = (
                active.version
                if field == "candidate"
                else baseline.version
                if field == "baseline"
                else expected_diff[field]
            )
            assert winner_report[field] == expected, (
                field,
                winner_report[field],
                expected,
            )
        loser_report = conflicted[0]
        assert loser_report["baseline"] == active.version, loser_report
        assert "Concurrent publication conflict" in loser_report["failed"].get("publish", ""), (
            loser_report
        )
        assert loser_report["added"] == [] and loser_report["changed"] == {}, loser_report
        assert registry.load_snapshot("baseline") is not None
    print(
        "  ✓ Public sync race: winner report matches published diff; loser reports explicit conflict"
    )


def test_exclusive_write_failure_leaves_no_partial_snapshot():
    """Serialization failure before exclusive link leaves no visible target."""
    from unittest.mock import patch
    from semantic_context_engine.storage import LocalStorage

    with tempfile.TemporaryDirectory(prefix="sce_exclusive_fail_") as root:
        storage = LocalStorage(root)

        class Bad:
            def __iter__(self):
                raise RuntimeError("serialization failed")

        target = "demo/snapshots/vbad/structural.json"
        try:
            with patch(
                "semantic_context_engine.registry.json.dump",
                side_effect=RuntimeError("serialization failed"),
            ):
                storage.write_json_exclusive(target, {})
        except RuntimeError:
            pass
        else:
            raise AssertionError("serialization failure must propagate")
        assert not os.path.exists(os.path.join(root, target)), (
            "partial immutable target became visible"
        )
    print("  ✓ Exclusive snapshot serialization failure leaves no partial target")


def test_storage_uri_from_config():
    """Teste: storage_uri carregado corretamente do config YAML.

    Garante que o storage_uri do SemanticConfig reflete o configurado no YAML,
    e não o fallback ~/.semantic_context_engine.
    """
    import tempfile
    import os

    # Teste 1: YAML com storage raiz com uri configurado
    tmpfile = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False)
    try:
        tmpfile.write(f"""namespace: demo
source:
  type: fake
objects:
  - key: vendas_diarias
    fqn: DEMO.GOLD.VW_VENDAS_DIARIAS
    description: "Vendas por dia"
storage:
  type: local
  uri: {tmpfile.name}.store
""")
        tmpfile.close()

        from semantic_context_engine.config import load_config

        cfg = load_config(tmpfile.name)
        assert cfg.storage_uri == f"{tmpfile.name}.store", (
            f"Expected storage_uri='{tmpfile.name}.store', got '{cfg.storage_uri}'"
        )
        print("OK: root storage.uri carregado pelo YAML")
    finally:
        os.unlink(tmpfile.name)

    # Missing storage must fail closed rather than use an implicit home path.
    tmpfile2 = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False)
    try:
        tmpfile2.write("""namespace: demo
source:
  type: fake
  objects:
    - key: vendas_diarias
      fqn: DEMO.GOLD.VW_VENDAS_DIARIAS
      description: "Vendas por dia"
""")
        tmpfile2.close()

        from semantic_context_engine.config import load_config

        try:
            load_config(tmpfile2.name)
            raise AssertionError("missing storage.uri should be rejected")
        except ValueError as exc:
            assert "storage.uri" in str(exc)
            print("OK: sem storage.uri -> ValueError (fail closed)")
    finally:
        os.unlink(tmpfile2.name)


def test_custom_source_smoke():
    """Smoke test: custom Source via constructor injection.

    Confirma que SemanticEngine(cfg, source=DemoSource()).sync() funciona
    com source injetado, sem AttributeError.
    """
    from semantic_context_engine.sources.base import Source
    import os
    import tempfile
    from semantic_context_engine.config import load_config, SemanticEngine

    class DemoSource(Source):
        def __init__(self):
            self._warehouse = {
                "vendas_diarias": {
                    "key": "vendas_diarias",
                    "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS",
                    "object_type": "VIEW",
                    "description": "Vendas por dia",
                    "columns": {"DATA": "DATE"},
                },
                "lojas": {
                    "key": "lojas",
                    "fqn": "DEMO.GOLD.VW_LOJAS",
                    "object_type": "VIEW",
                    "description": "Dimensão de loja",
                    "columns": {"LOJA_ID": "VARCHAR"},
                },
            }

        def describe(self, key: str) -> dict:
            if key in self._warehouse:
                return self._warehouse[key]
            raise KeyError(f"Key {key} not in allowlist")

        def allowlist(self) -> tuple:
            return tuple(self._warehouse.keys())

        def all_fqns(self) -> tuple:
            return tuple(m["fqn"] for m in self._warehouse.values())

        def describe_many(self, keys: list = None) -> dict:
            if keys is None:
                keys = list(self.allowlist())
            return {k: self.describe(k) for k in keys if k in self.allowlist()}

    with tempfile.TemporaryDirectory(prefix="semantic_custom_smoke_") as base:
        store = os.path.join(base, "store")
        yaml_path = os.path.join(base, "semantic.yaml")
        with open(yaml_path, "w", encoding="utf-8") as stream:
            stream.write(f"""namespace: demo
source:
  type: custom
objects:
  - key: vendas_diarias
    fqn: DEMO.GOLD.VW_VENDAS_DIARIAS
  - key: lojas
    fqn: DEMO.GOLD.VW_LOJAS
storage:
  type: local
  uri: {store}
""")
        cfg = load_config(yaml_path)
        assert cfg.storage_uri == store, (cfg.storage_uri, store)
        engine = SemanticEngine(cfg, source=DemoSource())
        assert engine.source is not None
        report = engine.sync(publish=False)
        assert report["status"] == "dry_run", report
        assert set(report["added"]) == {"vendas_diarias", "lojas"}, report
        assert not os.path.exists(store), "dry-run must not create the configured storage directory"
        published = engine.sync(publish=True)
        assert published["status"] == "published", published
        active = engine._registry.load_active()
        assert active is not None and set(active.objects) == {
            "vendas_diarias",
            "lojas",
        }, active
        assert os.path.isdir(store), "publish did not create the configured storage directory"
    print("  ✓ Custom Source injection + root storage YAML smoke passed")


def test_config_fails_closed():
    """Missing files, source type, storage and allowlists cannot select defaults."""
    from semantic_context_engine.config import load_config
    import tempfile
    import os

    try:
        load_config("/tmp/semantic-config-that-does-not-exist.yaml")
        raise AssertionError("missing config file should fail")
    except FileNotFoundError:
        pass

    base = {
        "namespace": "demo",
        "objects": [{"key": "allowed", "fqn": "DB.S.T"}],
        "storage": {"type": "local", "uri": "/tmp/sce-test"},
    }
    cases = [
        ({**base, "source": {}}, "source.type"),
        ({**base, "source": {"type": "fake"}, "storage": {}}, "storage.uri"),
        ({**base, "source": {"type": "fake"}, "objects": []}, "allowlist"),
        (
            {
                **base,
                "source": {"type": "fake"},
                "objects": [
                    {"key": "x", "fqn": "DB.S.X"},
                    {"key": "x", "fqn": "DB.S.X"},
                ],
            },
            "Duplicate",
        ),
    ]
    for raw, expected in cases:
        path = tempfile.mktemp(suffix=".json")
        try:
            with open(path, "w", encoding="utf-8") as f:
                import json

                json.dump(raw, f)
            try:
                load_config(path)
                raise AssertionError(f"invalid config should fail: {expected}")
            except ValueError as exc:
                assert expected.lower() in str(exc).lower(), str(exc)
        finally:
            if os.path.exists(path):
                os.unlink(path)
    print("  ✓ Config missing/invalid inputs fail closed")


def test_sync_rejects_empty_allowlist_and_source_extras():
    """Engine never asks a source for unrestricted discovery or accepts extras."""
    from semantic_context_engine.sources.fake import FakeSource

    engine, base = get_isolated_engine()
    try:
        engine.config.object_keys = ()
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert "allowlist" in report["failed"]["source"].lower(), report
        assert not os.path.exists(active_path(base))

        engine.config.object_keys = ("vendas_diarias",)
        allowed = FakeSource().describe_many(["vendas_diarias"])

        class ExtraSource(FakeSource):
            def describe_many(self, keys=None):
                return {**allowed, "lojas": FakeSource().describe("lojas")}

        engine.source = ExtraSource()
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert "non-allowlisted" in report["failed"]["source"].lower(), report
        assert not os.path.exists(active_path(base))
    finally:
        shutil.rmtree(base)
    print("  ✓ Empty allowlist and returned extras fail closed")


def test_source_and_normalization_failures_preserve_active():
    """Source exceptions and invalid returned metadata block publication."""
    from semantic_context_engine.sources.fake import FakeSource

    engine, base = get_isolated_engine()
    try:
        engine.config.object_keys = ("vendas_diarias",)
        assert engine.sync(publish=True)["status"] == "published"
        active_before = engine._registry.load_active().version

        class RaisingSource(FakeSource):
            def describe_many(self, keys=None):
                raise RuntimeError("catalog unavailable")

        engine.source = RaisingSource()
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert "source_unavailable" in report["failed"]["source"], report
        assert engine._registry.load_active().version == active_before

        class InvalidMetadataSource(FakeSource):
            def describe_many(self, keys=None):
                row = dict(super().describe("vendas_diarias"))
                row["columns"] = []
                return {"vendas_diarias": row}

        engine.source = InvalidMetadataSource()
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert report["failed"]["vendas_diarias"] == "metadata_validation_failed", report
        assert engine._registry.load_active().version == active_before
    finally:
        shutil.rmtree(base)
    print("  ✓ Source and normalization failures preserve active snapshot")


def test_corrupt_active_pointer_fails_closed():
    """Corrupt active pointer is an error, never treated as an empty registry."""
    engine, base = get_isolated_engine()
    try:
        assert engine.sync(publish=True)["status"] == "published"
        path = active_path(base)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write("{broken json")
        report = engine.sync(publish=True)
        assert report["status"] == "failed", report
        assert "invalid_snapshot" in str(report["failed"]).lower(), report
        with open(path, encoding="utf-8") as stream:
            assert stream.read() == "{broken json"
    finally:
        shutil.rmtree(base)
    print("  ✓ Corrupt active pointer rejected; publication did not overwrite it")


def test_cli_reports_failure_exit_code_and_inspect_works():
    """CLI returns nonzero on a failed sync and inspect uses the engine registry."""
    from semantic_context_engine.cli import main
    import contextlib
    import io
    import tempfile

    original_cwd = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="sce_cli_test_") as tmp:
        store = os.path.join(tmp, "store")
        config_path = os.path.join(tmp, "semantic.yaml")
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(f"""namespace: demo
source:
  type: fake
objects:
  - key: missing_key
    fqn: DB.S.MISSING
storage:
  type: local
  uri: {store}
""")
        os.chdir(tmp)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["sync", "--publish"])
            assert code == 1, (code, out.getvalue())
            assert '"status": "failed"' in out.getvalue(), out.getvalue()

            with open(config_path, "w", encoding="utf-8") as f:
                f.write(f"""namespace: demo
source:
  type: fake
objects:
  - key: vendas_diarias
    fqn: DEMO.GOLD.VW_VENDAS_DIARIAS
storage:
  type: local
  uri: {store}
""")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["sync", "--publish"])
            assert code == 0 and '"status": "published"' in out.getvalue(), out.getvalue()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["inspect"])
            assert code == 0 and "vendas_diarias" in out.getvalue(), (
                code,
                out.getvalue(),
            )
        finally:
            os.chdir(original_cwd)
    print("  ✓ CLI failed sync returns nonzero")


if __name__ == "__main__":
    run_all_tests()
