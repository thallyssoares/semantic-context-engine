"""Synthetic DuckDB-to-runtime consumer demo; safe to run from an installed wheel."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import duckdb
from semantic_context_engine import (DeterministicFakeLLM, LocalStorage, SemanticEngine,
                            append_tool_instructions, load_view)
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.duckdb import DuckDBSource


def run_demo(storage_root: str | None = None) -> dict:
    holder = tempfile.TemporaryDirectory(prefix="sce-vertical-") if storage_root is None else None
    root = Path(storage_root or holder.name).resolve()
    root.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE sales(day DATE, store_id INTEGER, product_id INTEGER, revenue DOUBLE)")
    connection.execute("INSERT INTO sales VALUES ('2026-01-01', 1, 11, 20), ('2026-01-01', 2, 12, 30), ('2026-01-02', 1, 11, 15)")
    connection.execute("CREATE TABLE stores(store_id INTEGER, region VARCHAR)")
    connection.execute("INSERT INTO stores VALUES (1, 'north'), (2, 'south')")
    connection.execute("CREATE TABLE monthly_targets(month DATE, store_id INTEGER, target DOUBLE)")
    connection.execute("INSERT INTO monthly_targets VALUES ('2026-01-01', 1, 100), ('2026-01-01', 2, 120)")
    connection.execute("CREATE TABLE events(event_id INTEGER, store_id INTEGER, event_type VARCHAR, payload JSON)")
    connection.execute("INSERT INTO events VALUES "
        "(1, 1, 'ruptura', '{\"product_id\":11,\"duration\":2}'), "
        "(2, 1, 'ruptura', '{\"product_id\":11,\"duration\":1}'), "
        "(3, 2, 'preco', '{\"product_id\":12,\"new_price\":75}')")

    objects = [{"key": key, "fqn": f"main.{key}"}
               for key in ("sales", "stores", "monthly_targets")]
    objects.append({"key": "events", "fqn": "main.events", "json_profiles": [{
        "column": "payload", "discriminator_column": "event_type",
        "approved_values": ["ruptura", "preco"], "max_keys": 8,
    }]})
    config = SemanticConfig({"namespace": "vertical_demo", "source": {"type": "duckdb"},
        "objects": objects, "storage": {"uri": str(root)},
        "relations": {"max_pairs_per_run": 20, "query_budget_per_pair": 1},
        "enrichment": {"query_budget_per_object": 2}})
    storage = LocalStorage(str(root))
    registry = Registry(storage, config.namespace)
    source = DuckDBSource(connection, objects)
    profile = source.profile_json_keys("events")
    assert profile["status"] == "complete", profile
    assert all("value" not in item for group in profile["slices"] for item in group["keys"])
    fake = DeterministicFakeLLM()
    engine = SemanticEngine(config, registry=registry, source=source, llm=fake)

    preview = engine.sync(publish=False, enrich=True, relations=True)
    assert preview["status"] == "dry_run", preview
    assert all(v["status"] in {"verified", "corrected"}
               for v in preview["enrichment"]["grain_checks"].values())
    assert preview["relations"]["accepted"] > 0, preview["relations"]
    # Human corrections are stored separately and take precedence in final view.
    registry.save_overrides({"schema_version": 1,
        "objects": {"sales": {"columns": {"revenue": {
            "description": "Receita diária revisada pelo time."}}}},
        "relationships": [{"id": "no_sales_events", "type": "forbidden",
            "source": "sales", "target": "events", "source_columns": ["store_id"],
            "target_columns": ["store_id"], "reason": "Agregue eventos antes de cruzar com vendas."}]})
    published = engine.sync(publish=True, enrich=True, relations=True)
    assert published["status"] == "published", published
    assert registry.load_active() is not None
    assert registry.load_semantic()["entities"]["sales"]["grain_check"]["status"] in {"verified", "corrected"}

    # This consumer-facing block is attached only when the caller confirms the
    # unified catalog tool made it through application feature flags.
    original_prompt = "Você é um agente de analytics."
    assert append_tool_instructions(original_prompt, tool_enabled=False) == original_prompt
    prompt = append_tool_instructions(original_prompt, tool_enabled=True)
    assert "D33 v1" in prompt

    view = load_view(storage, config.namespace)
    catalog_tool = view.as_tool()
    index = catalog_tool()
    detail = catalog_tool(["sales", "stores", "events"], columns=["revenue", "store_id"])
    assert index["status"] == "fresh"
    assert {item["chave"] for item in index["data"]} == {item["key"] for item in objects}
    assert detail["status"] == "fresh" and detail["data"]["disponivel"] is True, detail
    detail_data = detail["data"]
    assert next(c for c in detail_data["objetos"][0]["colunas"]
                if c["coluna"] == "revenue")["descricao"] == "Receita diária revisada pelo time."
    relations = detail_data["cruzamentos_entre_eles"]
    forbidden = next(r for r in relations if r["origem"] == "sales" and r["destino"] == "events")
    assert forbidden["tipo"] == "forbidden" and forbidden["servida"] is False
    assert forbidden["cuidado"] == "Agregue eventos antes de cruzar com vendas."
    assert any(r["tipo"] == "join" and r["servida"] for r in relations if r["destino"] == "stores")
    assert fake.calls.count("taxonomy") == 8, fake.calls  # four objects on dry-run and publish
    result = {"snapshot_version": registry.load_active().version,
        "objects": len(index["data"]), "enrichment_stages": fake.calls,
        "grain_statuses": {k: v["status"] for k, v in published["enrichment"]["grain_checks"].items()},
        "accepted_relations": published["relations"]["accepted"],
        "human_override_precedence": next(c for c in detail_data["objetos"][0]["colunas"]
                if c["coluna"] == "revenue")["descricao"],
        "forbidden_served": forbidden["servida"],
        "instruction_block_attached": "D33 v1" in prompt}
    result["profile_status"] = profile["status"]
    result["approved_profile_slices"] = [item["value"] for item in profile["slices"]]
    connection.close()
    if holder is not None:
        holder.cleanup()
    return result


if __name__ == "__main__":
    print(json.dumps(run_demo(sys.argv[1] if len(sys.argv) > 1 else None), indent=2))
