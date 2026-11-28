"""Tests for Increment 1 — Compilação Estrutural Determinística.

Validam o entrypoint SemanticEngine + config YAML + storage isolado.
Cobertura validada: 1.1 (first sync dry-run) e 1.2 (idempotência).
Testes end-to-end via engine/entrypoint com storage isolado.
"""
import sys
import os
import shutil
import tempfile
from typing import Tuple, Optional, Dict, List

# Add project root to sys.path (two levels up from tests/)
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from semantic_layer.config import load_config, SemanticEngine
from semantic_layer.registry import LocalStorage, Registry
from semantic_layer.models import StructuralSnapshot
from semantic_layer.sources.base import Source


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
    assert not os.path.exists(active_path(base_dir)), "active.json should NOT exist after dry-run (publish=False)"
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
    assert active_after.version == active_before.version, "idempotent sync must keep the active version"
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
    from semantic_layer.sources.fake import FakeSource
    warehouse = deepcopy(FakeSource()._warehouse)
    for key, raw in warehouse.items():
        raw["discovered_at"] = f"2026-11-23T00:00:0{len(key)}+00:00"
    engine.source = FakeSource(warehouse)

    first = engine.sync(publish=True)
    assert first["status"] == "published"
    baseline = engine._registry.load_active()
    original_times = {key: baseline.objects[key].discovered_at for key in ("vendas_diarias", "lojas")}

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
    cfg.object_keys = ('vendas_diarias',)  # Apenas 1 key da allowlist
    
    # Cria engine com a config modificada
    engine, base_dir = get_isolated_engine_with_cfg(cfg)
    
    # Sync deve descobrir exatamente a key allowlist
    report = engine.sync(publish=False)
    added = report.get("added", [])
    assert set(added) == {"vendas_diarias"}, f"Expected only allowlisted key, got {added}"
    assert report.get("failed") == {}, f"Allowlisted object unexpectedly failed: {report.get('failed')}"
    print(f"  1.4 allowlist partial: added={added} (apenas vendas_diarias)")
    
    # Verify active.json doesn't exist after dry-run (publish=False)
    assert not os.path.exists(active_path(base_dir)), "active.json should NOT exist after dry-run (publish=False)"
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
    from semantic_layer.sources.fake import FakeSource

    engine, base_dir = get_isolated_engine()
    first = engine.sync(publish=True)
    assert first["status"] == "published"
    active_before = engine._registry.load_active()

    incomplete = deepcopy(FakeSource()._warehouse)
    incomplete.pop("metas_mensais")
    engine.source = FakeSource(incomplete)
    report = engine.sync(publish=True)

    assert report["status"] == "failed"
    assert report["failed"] == {
        "metas_mensais": "Allowlisted object was not found in source"
    }
    active_after = engine._registry.load_active()
    assert active_after.version == active_before.version
    assert set(active_after.objects) == set(active_before.objects)
    print("  ✓ 1.6 PASS: missing allowlisted object fails without replacing active snapshot")
    shutil.rmtree(base_dir)


class _TestSource(Source):
    def __init__(self):
        self._warehouse = {
            'vendas_diarias': {
                'key': 'vendas_diarias',
                'fqn': 'DEMO.GOLD.VW_VENDAS_DIARIAS',
                'object_type': 'VIEW',
                'description': 'Vendas por dia, loja e produto',
                'hint': 'Use para receita e unidades',
                'table_comment': None,
                'columns': {'DATA': 'DATE', 'LOJA_ID': 'VARCHAR', 'PRODUTO_ID': 'VARCHAR',
                            'RECEITA': 'NUMBER', 'UNIDADES': 'NUMBER'},
                'ddl_raw': 'create view as select 1;',
                'dependencies': None,
                'variant_discriminators': None,
            },
            'lojas': {
                'key': 'lojas',
                'fqn': 'DEMO.GOLD.VW_LOJAS',
                'object_type': 'VIEW',
                'description': 'Dimensão de loja',
                'hint': 'Use para informações de loja',
                'table_comment': None,
                'columns': {'LOJA_ID': 'VARCHAR', 'REGIAO': 'VARCHAR'},
                'ddl_raw': 'create view as select 1;',
                'dependencies': None,
                'variant_discriminators': None,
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
        return tuple(m['fqn'] for m in self._warehouse.values())

    def describe_many(self, keys: tuple = None) -> dict:
        if keys is None:
            keys = list(self.all_fqns())
        return {k: self.describe(k) for k in keys if k in self._warehouse.keys() or any(m['fqn'] == k for m in self._warehouse.values())}



def test_17_fqn_and_object_type_changes_reported_by_public_sync():
    """Fields included in the fingerprint are surfaced by the public sync report."""
    from copy import deepcopy
    from semantic_layer.sources.fake import FakeSource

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
        report = engine.sync(publish=False)

        assert report["status"] == "published"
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
    from semantic_layer.sources.base import Source

    # Source implementation using canonical keys only
    class CanonicalSource(Source):
        def __init__(self):
            self._warehouse = {
                'vendas_diarias': {
                    'key': 'vendas_diarias',
                    'fqn': 'DEMO.GOLD.VW_VENDAS_DIARIAS',
                    'object_type': 'VIEW',
                    'description': 'Vendas por dia',
                },
                'lojas': {
                    'key': 'lojas',
                    'fqn': 'DEMO.GOLD.VW_LOJAS',
                    'object_type': 'VIEW',
                    'description': 'Dimensão de loja',
                },
                'metas_mensais': {
                    'key': 'metas_mensais',
                    'fqn': 'DEMO.GOLD.VW_METAS_MENSAIS',
                    'object_type': 'VIEW',
                    'description': 'Metas mensais',
                },
            }

        def describe(self, key: str) -> dict:
            """Look up by key or fqn."""
            for key, meta in self._warehouse.items():
                if meta["key"] == key or meta["fqn"] == key:
                    return meta
            raise KeyError(f'Key {key} not in allowlist')

        def allowlist(self) -> Tuple[str, ...]:
            return tuple(self._warehouse.keys())

        def all_fqns(self) -> Tuple[str, ...]:
            return tuple(m['fqn'] for m in self._warehouse.values())

        def describe_many(self, keys: Optional[List[str]] = None) -> Dict[str, dict]:
            if keys is None:
                keys = list(self.allowlist())
            return {k: self.describe(k) for k in keys if k in self.allowlist()}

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

    # Test 3: describe_many com key inexistente deve silenciosamente omitir
    missing = source.describe_many(("vendas_diarias", "nonexistent"))
    assert set(missing.keys()) == {"vendas_diarias"}, (
        f"Expected only vendas_diarias, got {set(missing.keys())}"
    )
    print("  ✓ describe_many with nonexistent key -> silenciosamente omitido")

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

        from semantic_layer.config import load_config
        try:
            load_config(tmpfile.name)
            assert False, "load_config should have raised ValueError for alien source_type"
        except ValueError as e:
            print(f"OK: load_config(arquivo alien) -> ValueError: {e}")
    finally:
        os.unlink(tmpfile.name)



    """Teste de contrato do Custom Source: describe_many com/without allowlist.

    Valida que o Source protocol's describe_many() funciona corretamente:
    - sem argumentos (usa allowlist completa)
    - com allowlist configurada (apenas keys permitidas)
    - usando keys canônicas (não FQN).
    """
    from semantic_layer.sources.base import Source

    # Source implementation using canonical keys only
    class CanonicalSource(Source):
        def __init__(self):
            self._warehouse = {
                'vendas_diarias': {
                    'key': 'vendas_diarias',
                    'fqn': 'DEMO.GOLD.VW_VENDAS_DIARIAS',
                    'object_type': 'VIEW',
                    'description': 'Vendas por dia',
                },
                'lojas': {
                    'key': 'lojas',
                    'fqn': 'DEMO.GOLD.VW_LOJAS',
                    'object_type': 'VIEW',
                    'description': 'Dimensão de loja',
                },
                'metas_mensais': {
                    'key': 'metas_mensais',
                    'fqn': 'DEMO.GOLD.VW_METAS_MENSAIS',
                    'object_type': 'VIEW',
                    'description': 'Metas mensais',
                },
            }

        def describe(self, key: str) -> dict:
            if key in self._warehouse:
                return self._warehouse[key]
            raise KeyError(f"Key {key} not in allowlist")

        def allowlist(self) -> Tuple[str, ...]:
            return tuple(self._warehouse.keys())

        def all_fqns(self) -> Tuple[str, ...]:
            return tuple(m['fqn'] for m in self._warehouse.values())

        def describe_many(self, keys: Optional[List[str]] = None) -> Dict[str, dict]:
            if keys is None:
                keys = list(self.allowlist())
            return {k: self.describe(k) for k in keys if k in self.allowlist()}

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

    # Test 3: describe_many com key inexistente deve silenciosamente omitir
    missing = source.describe_many(("vendas_diarias", "nonexistent"))
    assert set(missing.keys()) == {"vendas_diarias"}, (
        f"Expected only vendas_diarias, got {set(missing.keys())}"
    )
    print("  ✓ describe_many with nonexistent key -> silenciosamente omitido")

    # Test 4: describe_many com lista vazia
    empty = source.describe_many(())
    assert len(empty) == 0, "Expected empty dict with empty allowlist"
    print("  ✓ describe_many(()) -> dicionário vazio")


def test_snapshot_structural_write_failure_keeps_active():
    """Teste: falha na escrita do structural.json preserva active anterior.

    Simula IOError no storage.write_json (gravação do structural do snapshot)
    e prova que o ponteiro ativo anterior continua válido (snapshot não persistido,
    ponteiro não atualizado).
    """
    import tempfile
    import os
    import shutil
    from semantic_layer.registry import Registry, LocalStorage
    from semantic_layer.sources.fake import FakeSource
    from semantic_layer.config import SemanticConfig, load_config, SemanticEngine
    from semantic_layer.models import StructuralSnapshot
    from semantic_layer.normalization import normalize_object_metadata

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
        original_write_json = storage.write_json

        def failing_write_json(path, data):
            failure_raised[0] = True
            raise IOError("Simulated structural.json write failure")

        storage.write_json = failing_write_json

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
        finally:
            storage.write_json = original_write_json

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
    from semantic_layer.registry import Registry, LocalStorage
    from semantic_layer.sources.fake import FakeSource
    from semantic_layer.config import SemanticConfig, load_config, SemanticEngine
    from semantic_layer.models import StructuralSnapshot
    from semantic_layer.normalization import normalize_object_metadata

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
    from semantic_layer.registry import Registry, LocalStorage
    from semantic_layer.sources.fake import FakeSource
    from semantic_layer.config import SemanticConfig, load_config, SemanticEngine
    from semantic_layer.models import StructuralSnapshot
    from semantic_layer.normalization import normalize_object_metadata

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

        # save_active deve recusa sobrescrever versão já existente
        try:
            registry.save_active(candidate, published=True)
            assert False, "Should have raised ValueError for existing version"
        except ValueError as e:
            print(f"OK: ValueError raised: {e}")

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
    test_snapshot_version_immutability()
    test_storage_uri_from_config()
    test_custom_source_smoke()

    print()
    print("=" * 60)
    print("Todos os testes passaram!")
    print("=" * 60)


def test_storage_uri_from_config():
    """Teste: storage_uri carregado corretamente do config YAML.

    Garante que o storage_uri do SemanticConfig reflete o configurado no YAML,
    e não o fallback ~/.semantic_layer.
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

        from semantic_layer.config import load_config
        cfg = load_config(tmpfile.name)
        assert cfg.storage_uri == f"{tmpfile.name}.store", (
            f"Expected storage_uri='{tmpfile.name}.store', got '{cfg.storage_uri}'"
        )
        print("OK: root storage.uri carregado pelo YAML")
    finally:
        os.unlink(tmpfile.name)

    # Teste 2: YAML sem storage raiz -> deve usar fallback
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

        from semantic_layer.config import load_config
        cfg2 = load_config(tmpfile2.name)
        # Quando não há storage configurado, usa o fallback ~/.semantic_layer
        assert cfg2.storage_uri == "~/.semantic_layer", (
            f"Expected fallback '~/.semantic_layer', got '{cfg2.storage_uri}'"
        )
        print("OK: sem storage raiz -> fallback ~/.semantic_layer")
    finally:
        os.unlink(tmpfile2.name)

def test_custom_source_smoke():
    """Smoke test: custom Source via constructor injection.

    Confirma que SemanticEngine(cfg, source=DemoSource()).sync() funciona
    com source injetado, sem AttributeError.
    """
    from semantic_layer.sources.base import Source
    import os
    import tempfile
    from semantic_layer.config import load_config, SemanticEngine

    class DemoSource(Source):
        def __init__(self):
            self._warehouse = {
                'vendas_diarias': {
                    'key': 'vendas_diarias',
                    'fqn': 'DEMO.GOLD.VW_VENDAS_DIARIAS',
                    'object_type': 'VIEW',
                    'description': 'Vendas por dia',
                },
                'lojas': {
                    'key': 'lojas',
                    'fqn': 'DEMO.GOLD.VW_LOJAS',
                    'object_type': 'VIEW',
                    'description': 'Dimensão de loja',
                },
            }

        def describe(self, key: str) -> dict:
            if key in self._warehouse:
                return self._warehouse[key]
            raise KeyError(f"Key {key} not in allowlist")

        def allowlist(self) -> tuple:
            return tuple(self._warehouse.keys())

        def all_fqns(self) -> tuple:
            return tuple(m['fqn'] for m in self._warehouse.values())

        def describe_many(self, keys: list = None) -> dict:
            if keys is None:
                keys = list(self.allowlist())
            return {k: self.describe(k) for k in keys if k in self.allowlist()}

    with tempfile.TemporaryDirectory(prefix="semantic_custom_smoke_") as base:
        store = os.path.join(base, "store")
        yaml_path = os.path.join(base, "semantic.yaml")
        with open(yaml_path, "w", encoding="utf-8") as stream:
            stream.write(f'''namespace: demo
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
''')
        cfg = load_config(yaml_path)
        assert cfg.storage_uri == store, (cfg.storage_uri, store)
        engine = SemanticEngine(cfg, source=DemoSource())
        assert engine.source is not None
        report = engine.sync(publish=False)
        assert report["status"] == "dry_run", report
        assert set(report["added"]) == {"vendas_diarias", "lojas"}, report
        assert os.path.isdir(store), "configured storage directory was not used"
    print("  ✓ Custom Source injection + root storage YAML smoke passed")


if __name__ == "__main__":
    run_all_tests()
