"""Synthetic V3 consumer demo; safe to run from an installed wheel or sdist."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import duckdb
from semantic_context_engine import (
    DeterministicFakeLLM,
    LocalStorage,
    SemanticEngine,
    append_tool_instructions,
    load_view,
)
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.duckdb import DuckDBSource


class ReferenceDemoLLM(DeterministicFakeLLM):
    """Scripted fake for the shared synthetic gold fixture; never a model score."""

    def generate(self, stage, context, schema, *, timeout_seconds=30):
        result = dict(super().generate(stage, context, schema, timeout_seconds=timeout_seconds))
        if stage == "families":
            key = context["key"]
            roles = {
                "sales": {
                    "day": "date",
                    "store_id": "id",
                    "product_id": "id",
                    "channel": "dimension",
                    "revenue": "additive_measure",
                    "revenue_gross": "additive_measure",
                    "orders": "additive_measure",
                    "average_ticket": "non_additive_measure",
                },
                "stores": {"store_id": "id", "region": "dimension", "city": "dimension"},
                "monthly_targets": {
                    "month": "date",
                    "store_id": "id",
                    "target": "additive_measure",
                },
                "events": {
                    "event_id": "id",
                    "ts": "date",
                    "event_type": "dimension",
                    "payload": "dimension",
                },
            }[key]
            for column in result["columns"]:
                name = column["name"]
                column["role"] = roles[name]
                column["family"] = (
                    "measure"
                    if "measure" in roles[name]
                    else "time"
                    if roles[name] == "date"
                    else "entity"
                )
                if key == "sales" and name == "average_ticket":
                    column["recompute_candidates"] = [
                        ["revenue", "orders"],
                        ["revenue_gross", "orders"],
                    ]
            return result
        if stage == "synthesis":
            grains = {
                "sales": ["day", "store_id", "product_id"],
                "stores": ["store_id"],
                "monthly_targets": ["month", "store_id"],
                "events": ["event_id"],
            }
            return {
                "grain": grains[context["key"]],
                "time_column": "day"
                if context["key"] == "sales"
                else "month"
                if context["key"] == "monthly_targets"
                else "ts"
                if context["key"] == "events"
                else None,
                "limitations": [],
            }
        if stage == "grain_correction":
            if context["key"] == "sales":
                return {"grain": [*context["grain"], "channel"]}
            return {"grain": list(context["grain"])}
        if stage == "relations":
            objects = context["objects"]
            proposals = []
            if {"events", "sales"} <= set(objects):
                proposals.append(
                    {
                        "source": "events",
                        "target": "sales",
                        "source_keys": ["payload", "ts"],
                        "target_keys": ["product_id", "day"],
                        "transformations": [
                            {
                                "source_transform": "json_path",
                                "source_path": "$.product_id",
                                "target_transform": "identity",
                            },
                            {"source_transform": "date", "target_transform": "date"},
                        ],
                        "conditions": [
                            {
                                "side": "source",
                                "column": "event_type",
                                "operator": "eq",
                                "value": "ruptura",
                            }
                        ],
                    }
                )
            return {"proposals": proposals, "annotations": []}
        return result


def _create_reference_data(connection):
    connection.execute(
        "CREATE TABLE sales (day DATE, store_id INTEGER, product_id INTEGER, channel VARCHAR, "
        "revenue DECIMAL(12,2), revenue_gross DECIMAL(12,2), orders INTEGER, "
        "average_ticket DECIMAL(12,2))"
    )
    connection.execute(
        "INSERT INTO sales VALUES "
        "('2026-03-01', 1, 11, 'web', 100, 110, 2, 50), "
        "('2026-03-01', 1, 11, 'store', 60, NULL, 1, 60), "
        "('2026-03-02', 1, 12, 'web', 40, 44, 4, 10), "
        "('2026-03-02', 2, 11, 'store', 200, NULL, 5, 40)"
    )
    connection.execute("CREATE TABLE stores (store_id INTEGER, region VARCHAR, city VARCHAR)")
    connection.execute("INSERT INTO stores VALUES (1, 'north', 'A'), (2, 'south', 'B')")
    connection.execute(
        "CREATE TABLE monthly_targets (month DATE, store_id INTEGER, target DECIMAL(12,2))"
    )
    connection.execute(
        "INSERT INTO monthly_targets VALUES ('2026-03-01', 1, 150), ('2026-03-01', 2, 250)"
    )
    connection.execute(
        "CREATE TABLE events (event_id INTEGER, ts TIMESTAMP, event_type VARCHAR, payload JSON)"
    )
    connection.execute(
        "INSERT INTO events VALUES "
        "(1, '2026-03-01 09:00:00', 'ruptura', '{\"store_id\":1,\"product_id\":11,\"duration\":2}'), "
        "(2, '2026-03-01 10:00:00', 'ruptura', '{\"store_id\":1,\"product_id\":11,\"duration\":1}'), "
        "(3, '2026-03-02 08:00:00', 'preco', '{\"store_id\":2,\"product_id\":11,\"new_price\":75}')"
    )


def _reference_objects():
    """Return the canonical synthetic catalog allowlist and profiling policy."""
    return [
        {
            "key": "sales",
            "fqn": "main.sales",
            "discriminator_profiles": [{"column": "channel", "approved_values": ["web", "store"]}],
        },
        {
            "key": "stores",
            "fqn": "main.stores",
            "hierarchy_columns": ["region", "city", "store_id"],
        },
        {"key": "monthly_targets", "fqn": "main.monthly_targets"},
        {
            "key": "events",
            "fqn": "main.events",
            "discriminator_profiles": [
                {"column": "event_type", "approved_values": ["ruptura", "preco"]}
            ],
            "json_profiles": [
                {
                    "column": "payload",
                    "discriminator_column": "event_type",
                    "approved_values": ["ruptura", "preco"],
                    "max_keys": 8,
                    "max_depth": 2,
                }
            ],
        },
    ]


def run_demo(storage_root: str | None = None) -> dict:
    holder = tempfile.TemporaryDirectory(prefix="sce-vertical-") if storage_root is None else None
    root = Path(storage_root or holder.name).resolve()
    root.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(":memory:")
    _create_reference_data(connection)
    gold = connection.execute(
        "SELECT count(*), count(DISTINCT (day, store_id, product_id)), "
        "count(DISTINCT (day, store_id, product_id, channel)), "
        "sum(revenue), sum(orders), avg(average_ticket), "
        "sum(revenue) / nullif(sum(orders), 0) FROM sales"
    ).fetchone()
    assert gold == (4, 3, 4, 400, 12, 40.0, 400 / 12), gold
    gross = connection.execute(
        "SELECT channel, count(*), count(revenue_gross) FROM sales GROUP BY channel ORDER BY channel"
    ).fetchall()
    assert gross == [("store", 2, 0), ("web", 2, 2)], gross
    target_gold = connection.execute(
        "SELECT sum(target), (SELECT sum(t.target) FROM sales s JOIN monthly_targets t "
        "ON date_trunc('month', s.day) = t.month AND s.store_id = t.store_id), "
        "(SELECT sum(t.target) FROM (SELECT date_trunc('month', day) AS month, store_id, "
        "sum(revenue) AS revenue FROM sales GROUP BY 1, 2) s JOIN monthly_targets t "
        "ON s.month = t.month AND s.store_id = t.store_id), "
        "(SELECT sum(target) FROM monthly_targets) FROM monthly_targets"
    ).fetchone()
    assert target_gold == (400, 700, 400, 400), target_gold
    event_gold = connection.execute(
        "SELECT count(*) FROM events e JOIN sales s "
        "ON e.event_type = 'ruptura' "
        "AND cast(json_extract_string(e.payload, '$.product_id') AS INTEGER) = s.product_id "
        "AND cast(e.ts AS DATE) = s.day"
    ).fetchone()[0]
    assert event_gold == 4, event_gold

    objects = _reference_objects()
    config = SemanticConfig(
        {
            "namespace": "vertical_demo",
            "source": {"type": "duckdb"},
            "objects": objects,
            "storage": {"uri": str(root)},
            "relations": {
                "max_pairs_per_run": 20,
                "query_budget_per_pair": 4,
                "min_match_rate": 0.2,
            },
            "enrichment": {
                "query_budget_per_object": 2,
                "formula_query_budget_per_object": 4,
                "discriminator_query_budget_per_object": 1,
                "hierarchy_query_budget_per_object": 6,
            },
        }
    )
    storage = LocalStorage(str(root))
    registry = Registry(storage, config.namespace)
    source = DuckDBSource(connection, objects)
    profile = source.profile_json_keys("events")
    assert profile["status"] == "complete", profile
    profile_rows = [key for group in profile["slices"] for key in group["keys"]]
    assert {item["key"] for item in profile_rows} >= {"store_id", "product_id"}
    assert all("value" not in item for item in profile_rows)

    llm = ReferenceDemoLLM()
    engine = SemanticEngine(config, registry=registry, source=source, llm=llm)
    original_prompt = "You are an analytics agent."
    assert append_tool_instructions(original_prompt, tool_enabled=False) == original_prompt
    prompt = append_tool_instructions(original_prompt, tool_enabled=True)
    assert "D33 v1" in prompt

    first = engine.sync(publish=True, enrich=True, relations=True)
    assert first["status"] == "published", first
    semantic = registry.load_semantic()
    sales_entity = semantic["entities"]["sales"]
    assert sales_entity["grain"] == ["day", "store_id", "product_id", "channel"]
    assert sales_entity["grain_check"]["status"] == "corrected"
    assert all(
        item["status"] == "verified"
        for item in sales_entity["discriminator_grain_evidence"][0]["slices"]
    )
    ticket = next(col for col in sales_entity["columns"] if col["name"] == "average_ticket")
    assert ticket["formula_choice_status"] == "unique_full_coverage"
    assert ticket["recompute_from"] == ["revenue", "orders"]
    gross_coverage = [
        row
        for item in sales_entity["formula_coverage"]
        if item["column"] == "revenue_gross"
        for row in item["slices"]
    ]
    assert any(item["slice"] == "store" and item["non_null"] == 0 for item in gross_coverage)
    assert any(
        hierarchy.get("status") == "verified"
        for hierarchy in semantic["entities"]["stores"]["hierarchy_evidence"]
    )
    sales_target_temporal = [
        rel
        for rel in semantic["relationships"]
        if rel["source"] == "sales"
        and rel["target"] == "monthly_targets"
        and rel["type"] == "temporal"
    ]
    assert sales_target_temporal, semantic["relationships"]
    assert any("not evidence of causation" in rel["caution"] for rel in sales_target_temporal)
    event_conditional = [
        rel
        for rel in semantic["relationships"]
        if rel["source"] == "events" and rel["target"] == "sales" and rel.get("conditions")
    ]
    assert event_conditional, semantic["relationships"]
    assert event_conditional[0]["verdict"] == "warning_many_to_many", event_conditional[0]
    assert event_conditional[0]["metrics"]["joined_rows"] == event_gold
    assert "can multiply rows" in event_conditional[0]["caution"]
    assert event_conditional[0]["metrics"]["condition_scope"] == "filtered_rows_on_declared_sides"
    assert event_conditional[0]["metrics"]["conditions_applied"] == 1
    registry.save_overrides(
        {
            "schema_version": 1,
            "objects": {
                "sales": {
                    "columns": {
                        "revenue": {"description": "Human reviewed net revenue."},
                        "average_ticket": {
                            "formula": {
                                "expression": "SUM(revenue) / SUM(orders)",
                                "recompute_from": ["revenue", "orders"],
                                "aggregation": "ratio_of_sums",
                            }
                        },
                    }
                }
            },
            "relationships": [
                {
                    "id": "forbid_events_targets",
                    "type": "forbidden",
                    "source": "events",
                    "target": "monthly_targets",
                    "source_columns": ["event_id"],
                    "target_columns": ["store_id"],
                    "reason": "Do not directly join event rows to monthly targets.",
                }
            ],
        }
    )
    second = engine.sync(publish=True, enrich=True, relations=True)
    assert second["status"] == "published", second
    assert second["relations"]["aggregate_queries"] == 0, second["relations"]
    calls_after_override_sync = list(llm.calls)
    third = engine.sync(publish=True, enrich=True, relations=True)
    assert third["status"] == "no_changes", third
    assert third["relations"]["aggregate_queries"] == 0, third["relations"]
    assert llm.calls == calls_after_override_sync

    semantic = registry.load_semantic()
    view = load_view(storage, config.namespace)
    catalog_tool = view.as_tool()
    index = catalog_tool()
    detail = catalog_tool(
        ["sales", "stores", "monthly_targets"], columns=["revenue", "average_ticket", "target"]
    )
    events_sales_detail = catalog_tool(["events", "sales"])
    events_targets_detail = catalog_tool(["events", "monthly_targets"])
    assert index["status"] == "fresh"
    assert {item["chave"] for item in index["data"]} == {item["key"] for item in objects}
    assert detail["status"] == "fresh" and detail["data"]["disponivel"] is True, detail
    detail_data = detail["data"]
    sales_detail = next(item for item in detail_data["objetos"] if item["chave"] == "sales")
    revenue = next(col for col in sales_detail["colunas"] if col["coluna"] == "revenue")
    assert revenue["descricao"] == "Human reviewed net revenue."
    average_ticket = next(
        col for col in sales_detail["colunas"] if col["coluna"] == "average_ticket"
    )
    assert average_ticket["formula_status"] == "schema_valid_unverified"
    assert average_ticket["recalcular_de"] == ["revenue", "orders"]
    forbidden = next(
        rel
        for rel in events_targets_detail["data"]["cruzamentos_entre_eles"]
        if rel["tipo"] == "forbidden"
        and {rel["origem"], rel["destino"]} == {"events", "monthly_targets"}
    )
    assert forbidden["servida"] is False
    assert forbidden["cuidado"] == "Do not directly join event rows to monthly targets."
    runtime_temporal = next(
        rel
        for rel in detail_data["cruzamentos_entre_eles"]
        if rel["tipo"] == "temporal"
        and {rel["origem"], rel["destino"]} == {"sales", "monthly_targets"}
    )
    assert "not evidence of causation" in runtime_temporal["cuidado"]
    conditional_runtime = next(
        rel for rel in events_sales_detail["data"]["cruzamentos_entre_eles"] if rel.get("condicoes")
    )
    assert conditional_runtime["match"] == 1.0
    assert conditional_runtime["match_destino"] == 1 / 3

    # Runtime depends only on catalog storage: after closing DuckDB, it returns
    # the last published bundle without the compiler, source or LLM.
    connection.close()
    llm.generate = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("runtime called provider")
    )
    source.relationship_metrics = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("runtime queried the warehouse")
    )
    runtime_only = load_view(storage, config.namespace).as_tool()(["sales"])
    assert runtime_only["status"] == "fresh"
    assert runtime_only["catalog_version"] == registry.load_active().version

    result = {
        "snapshot_version": registry.load_active().version,
        "objects": len(index["data"]),
        "formula_ratio_of_sums": 400 / 12,
        "naive_mean_of_rates": 40,
        "target_naive_join": int(target_gold[1]),
        "target_preaggregated": int(target_gold[2]),
        "target_reference": int(target_gold[3]),
        "event_temporal_join_rows": event_gold,
        "sales_grain": sales_entity["grain"],
        "profile_status": profile["status"],
        "approved_profile_slices": [item["value"] for item in profile["slices"]],
        "verified_hierarchy_count": sum(
            item.get("status") == "verified"
            for item in semantic["entities"]["stores"]["hierarchy_evidence"]
        ),
        "temporal_relation_validated": True,
        "conditional_relation_validated": True,
        "incremental_queries_after_publish": second["relations"]["aggregate_queries"],
        "human_formula_precedence": average_ticket["recalcular_de"],
        "forbidden_served": forbidden["servida"],
        "runtime_without_source_or_provider": runtime_only["status"],
        "instruction_block_attached": "D33 v1" in prompt,
        "provider_results": "unknown (fake-only demo)",
        "agent_ab_quality": "unsupported",
    }
    if holder is not None:
        holder.cleanup()
    return result


if __name__ == "__main__":
    print(json.dumps(run_demo(sys.argv[1] if len(sys.argv) > 1 else None), indent=2))
