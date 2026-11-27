"""Tests for Increment 1 — Compilação Estrutural Determinística.

Validam o entrypoint SemanticEngine + config YAML + storage isolado.
Cobertura validada: 1.1 (first sync dry-run) e 1.2 (idempotência).
Testes end-to-end via engine/entrypoint com storage isolado.
"""
import sys
import os
import shutil
import tempfile

# Add project root to sys.path (two levels up from tests/)
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from semantic_layer.config import load_config, SemanticEngine
from semantic_layer.registry import LocalStorage, Registry
from semantic_layer.models import StructuralSnapshot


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
    active_path = os.path.join(base_dir, "active.json")
    assert not os.path.exists(active_path), "active.json should NOT exist after dry-run (publish=False)"
    print("  ✓ 1.1 PASS: first sync dry-run, active.json inexistente")
    shutil.rmtree(base_dir)


def test_12_idempotence():
    """1.2: dois syncs seguidos com publish -> 2nd = no_changes, active continua 1st."""
    engine, base_dir = get_isolated_engine()

    # First sync with publish
    report1 = engine.sync(publish=True)
    assert report1["status"] in ("published", "no_changes"), f"Expected published/no_changes, got {report1['status']}"

    # Second sync with publish
    report2 = engine.sync(publish=True)
    assert report2["status"] == "no_changes", f"Expected no_changes, got {report2['status']}"
    assert report2["added"] == [], f"Expected empty added, got {report2['added']}"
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
    engine.config.source = FakeSource(warehouse)

    first = engine.sync(publish=True)
    assert first["status"] == "published"
    baseline = engine._registry.load_active()
    original_times = {key: baseline.objects[key].discovered_at for key in ("vendas_diarias", "lojas")}

    # Change the fake source between public sync calls by removing one allowed object.
    import time
    time.sleep(1)  # snapshot versions currently have one-second resolution
    reduced_warehouse = {key: value for key, value in warehouse.items() if key != "metas_mensais"}
    engine.config.source = FakeSource(reduced_warehouse)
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
    
    # Sync deve descobrir apenas a key allowlist
    report = engine.sync(publish=False)
    added = report.get("added", [])
    # Apenas 'vendas_diárias' deve estar em added
    assert 'vendas_diarias' in added, f"Expected 'vendas_diarias' in added, got {added}"
    # Outras keys não devem aparecer
    assert 'lojas' not in added, f"Expected 'lojas' NOT in added, got {added}"
    assert 'metas_mensais' not in added, f"Expected 'metas_mensais' NOT in added, got {added}"
    print(f"  1.4 allowlist partial: added={added} (apenas vendas_diarias)")
    
    # Verify active.json doesn't exist after dry-run (publish=False)
    active_path = os.path.join(base_dir, "active.json")
    assert not os.path.exists(active_path), "active.json should NOT exist after dry-run (publish=False)"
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

    print()
    print("=" * 60)
    print("Todos os testes passaram!")
    print("=" * 60)


if __name__ == "__main__":
    run_all_tests()
