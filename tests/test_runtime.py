"""Read-only runtime view tests using only a synthetic local catalog."""
import json

from semantic_layer import load_view
from semantic_layer.config import SemanticConfig, SemanticEngine
from semantic_layer.enrichment import DeterministicFakeLLM
from semantic_layer.registry import LocalStorage, Registry
from semantic_layer.runtime import RuntimeView
from semantic_layer.sources.fake import FakeSource


def _published(tmp_path):
    cfg = SemanticConfig({"namespace": "runtime_test", "source": {"type": "fake"},
        "objects": [{"key": k, "fqn": f"DEMO.GOLD.{k.upper()}"}
                    for k in ("vendas_diarias", "lojas", "metas_mensais")],
        "storage": {"uri": str(tmp_path)}, "relations": {"max_pairs_per_run": 20}})
    source = FakeSource()
    llm = DeterministicFakeLLM()
    registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=source, llm=llm)
    report = engine.sync(publish=True, enrich=True, relations=True)
    assert report["status"] == "published", report
    return cfg, registry


def test_runtime_roundtrip_precedence_filters_and_read_only(tmp_path):
    cfg, registry = _published(tmp_path)
    semantic = registry.load_semantic()
    semantic["entities"]["vendas_diarias"]["hierarchies"] = [["REGIAO", "LOJA_ID"]]
    semantic["relationships"] = [
        {"id": f"r{i}", "type": "join", "source": "vendas_diarias", "target": "lojas",
         "source_keys": ["LOJA_ID"], "target_keys": ["LOJA_ID"], "verdict": "accepted",
         "metrics": {"cardinality": "N:1", "fanout": i + 1, "source_match_rate": .99,
                     "target_match_rate": .98}, "served": True}
        for i in range(3)]
    semantic["relationships"].extend([
        {"id": f"other{i}", "type": "join", "source": "vendas_diarias", "target": "metas_mensais",
         "source_keys": ["LOJA_ID"], "target_keys": ["LOJA_ID"], "verdict": verdict,
         "metrics": {"cardinality": "N:1", "fanout": fanout, "source_match_rate": .99,
                     "target_match_rate": .98}, "served": True}
        for i, (verdict, fanout) in enumerate([("warning_many_to_many", 4), ("accepted", 3),
                                                ("accepted", 1)])])
    registry.storage.write_json(
        f"{cfg.namespace}/snapshots/{registry.load_active().version}/semantic.json", semantic)
    registry.save_overrides({"schema_version": 1,
        "entities": {"vendas_diarias": {"description": "Descrição humana",
            "grain": ["DATA", "LOJA_ID"], "columns": {"RECEITA": {
                "role": "additive_measure", "description": "Receita líquida",
                "formula": {"recompute_from": ["SEGREDO"]}},
                "AUSENTE": {"formula": {"recompute_from": ["SEGREDO"]}}}}},
        "relationships": [
            {"id": "human_forbidden", "type": "forbidden", "source": "vendas_diarias",
             "target": "lojas", "source_columns": ["LOJA_ID"], "target_columns": ["LOJA_ID"],
             "reason": "Agregue antes da junção."},
            {"id": "unsafe", "type": "join", "source": "vendas_diarias", "target": "lojas",
             "source_columns": ["MISSING"], "target_columns": ["LOJA_ID"], "reason": "bad"}]})

    class ReadOnlyStorage(LocalStorage):
        def write_json(self, *args, **kwargs): raise AssertionError("runtime attempted write_json")
        def write_json_exclusive(self, *args, **kwargs): raise AssertionError("runtime attempted write")
        def compare_and_swap_json(self, *args, **kwargs): raise AssertionError("runtime attempted CAS")

    runtime = load_view(ReadOnlyStorage(str(tmp_path)), cfg.namespace)
    index = runtime.as_tool()
    assert len(index) == 3 and set(index[0]) == {"chave", "tabela", "descricao"}, index
    response = runtime.as_tool(["vendas_diarias", "lojas"], columns=["RECEITA"])
    sales = response["objetos"][0]
    assert sales["grao"] == ["DATA", "LOJA_ID"]
    assert sales["colunas"][0]["descricao"] == "Receita líquida"
    assert sales["hierarquias"] == [["REGIAO", "LOJA_ID"]]
    assert len(response["cruzamentos_entre_eles"]) == 1
    assert response["cruzamentos_entre_eles"][0]["tipo"] == "forbidden"
    assert response["cruzamentos_entre_eles"][0]["veredito"] == "forbidden"
    assert response["cruzamentos_entre_eles"][0]["servida"] is False
    assert response["cruzamentos_entre_eles"][0]["cuidado"] == "Agregue antes da junção."
    assert len(response["cruzamentos_com_outros"]) == 2
    assert [r["fanout"] for r in response["cruzamentos_com_outros"]] == [1, 3]
    assert len(response["override_conflicts"]) == 4
    assert {c["reason"] for c in response["override_conflicts"]} == {"column_reference_missing"}
    over_limit = runtime.detail(["a", "b", "c", "d"])
    assert over_limit["disponivel"] is False
    duplicate = runtime.detail(["lojas", "lojas"])
    assert duplicate["disponivel"] is False

    # The generated accepted join above is superseded by the human prohibition
    # in every public runtime surface; the stored override remains intact.
    via_tool = runtime.as_tool(["vendas_diarias", "lojas"])
    forbidden = via_tool["cruzamentos_entre_eles"][0]
    assert forbidden["id"] == "human_forbidden"
    assert forbidden["tipo"] == "forbidden" and forbidden["servida"] is False
    assert registry.load_overrides()["relationships"][0]["type"] == "forbidden"
    assert response["cruzamentos_com_outros"]
    assert all(r["servida"] for r in response["cruzamentos_com_outros"])


def test_runtime_stale_cache_and_unavailable_without_cache(tmp_path):
    cfg, registry = _published(tmp_path)

    class FlakyStorage(LocalStorage):
        fail = False
        def read_json(self, *args, **kwargs):
            if self.fail: raise OSError("synthetic storage outage")
            return super().read_json(*args, **kwargs)

    storage = FlakyStorage(str(tmp_path))
    view = RuntimeView(storage, cfg.namespace, ttl_seconds=0)
    assert len(view.as_tool()) == 3
    storage.fail = True
    stale = view.as_tool(["lojas"])
    assert stale["disponivel"] is True and stale["estado"] == "stale", stale

    empty = RuntimeView(FlakyStorage(str(tmp_path / "missing")), "missing_ns", ttl_seconds=0)
    unavailable = empty.as_tool()
    assert unavailable["disponivel"] is False and "FileNotFoundError" in unavailable["motivo"]
    assert not (tmp_path / "missing").exists(), "runtime must not create storage directories"
