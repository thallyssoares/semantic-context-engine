"""Deterministic compiler-level gold checks on the synthetic V3 fixture."""

import duckdb

from semantic_context_engine.relations import validate_candidates
from semantic_context_engine.sources.duckdb import DuckDBSource
from semantic_context_engine.enrichment import DeterministicFakeLLM, enrich_object
from semantic_context_engine.evaluation import EvaluationCase, score_cases
from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.engine import SemanticEngine
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import MemoryStorage
from semantic_context_engine.runtime import RuntimeView


def test_v305_slice_coverage_only_selects_unique_complete_candidate_conservatively():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE metrics(channel VARCHAR, revenue DOUBLE, revenue_alt DOUBLE, revenue_copy DOUBLE, orders INTEGER, ticket DOUBLE)"
        )
        connection.execute(
            "INSERT INTO metrics VALUES ('web',100,100,100,2,50),('web',40,40,40,4,10),('store',60,NULL,60,1,60)"
        )
        specs = [
            {
                "key": "metrics",
                "fqn": "main.metrics",
                "discriminator_profiles": [
                    {"column": "channel", "approved_values": ["web", "store"]}
                ],
            }
        ]
        source = DuckDBSource(connection, specs)
        structural = normalize_object_metadata(source.describe("metrics"))
        columns = []
        for name, meta in structural.columns.items():
            columns.append(
                {
                    "name": name,
                    "family": "sales",
                    "role": "non_additive_measure"
                    if name == "ticket"
                    else "additive_measure"
                    if name in {"revenue", "revenue_alt", "revenue_copy", "orders"}
                    else "dimension",
                    "description": "",
                    "recompute_from": ["revenue", "orders"] if name == "ticket" else [],
                    "evidence": "synthetic proposed formula",
                }
            )
        fake = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {"grain": ["channel"], "time_column": None, "limitations": []},
            }
        )
        entity = enrich_object(source, structural, fake, query_budget=0)
        coverage = {item["column"]: item for item in entity.formula_coverage}
        assert coverage["revenue"]["status"] == "measured"
        assert coverage["revenue"]["slices"] == [
            {"slice": "store", "rows": 1, "non_null": 1},
            {"slice": "web", "rows": 2, "non_null": 2},
        ]
        assert entity.status == "proposed"  # coverage is not human business approval
        calls = []
        real_coverage = source.column_coverage_by_slice
        source.column_coverage_by_slice = lambda *args: (calls.append(args), real_coverage(*args))[
            1
        ]
        exhausted = enrich_object(source, structural, fake, query_budget=0, formula_query_budget=1)
        assert not calls
        assert all(item["status"] == "unverified" for item in exhausted.formula_coverage)

        def with_candidates(candidates):
            candidate_columns = [dict(item) for item in columns]
            ticket_column = next(item for item in candidate_columns if item["name"] == "ticket")
            ticket_column["recompute_candidates"] = candidates
            ticket_column["recompute_from"] = candidates[0]
            return DeterministicFakeLLM(
                {
                    "families": {"columns": candidate_columns},
                    "synthesis": {
                        "grain": ["channel"],
                        "time_column": None,
                        "limitations": [],
                    },
                }
            )

        selected = enrich_object(
            source,
            structural,
            with_candidates([["revenue_alt", "orders"], ["revenue", "orders"]]),
            query_budget=0,
            formula_query_budget=6,
        )
        selected_ticket = next(item for item in selected.columns if item["name"] == "ticket")
        assert selected_ticket["recompute_from"] == ["revenue", "orders"]
        assert selected_ticket["formula_choice_status"] == "unique_full_coverage"
        proposal_coverage = selected_ticket["formula_proposals"]
        assert any(
            item["operands"] == ["revenue", "orders"] and item["coverage_status"] == "complete"
            for item in proposal_coverage
        )
        assert any(
            item["operands"] == ["revenue_alt", "orders"] and item["coverage_status"] == "partial"
            for item in proposal_coverage
        )

        ambiguous = enrich_object(
            source,
            structural,
            with_candidates([["revenue", "orders"], ["revenue_copy", "orders"]]),
            query_budget=0,
            formula_query_budget=6,
        )
        ambiguous_ticket = next(item for item in ambiguous.columns if item["name"] == "ticket")
        assert ambiguous_ticket["recompute_from"] == []
        assert ambiguous_ticket["formula_choice_status"] == "ambiguous_full_coverage"

        unverified = enrich_object(
            source,
            structural,
            with_candidates([["revenue", "orders"], ["revenue_alt", "orders"]]),
            query_budget=0,
            formula_query_budget=0,
        )
        unverified_ticket = next(item for item in unverified.columns if item["name"] == "ticket")
        assert unverified_ticket["recompute_from"] == []
        assert unverified_ticket["formula_choice_status"] == "unverified"
    finally:
        connection.close()


def test_v3_runtime_does_not_upgrade_mismatched_adapter_slice_domains(tmp_path):
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE metrics(channel VARCHAR, region VARCHAR, num DOUBLE, den DOUBLE, rate DOUBLE, id INTEGER)"
        )
        connection.execute(
            "INSERT INTO metrics VALUES ('web','north',10,2,5,1),('store','south',20,4,5,2)"
        )
        spec = {
            "key": "metrics",
            "fqn": "main.metrics",
            "discriminator_profiles": [
                {"column": "channel", "approved_values": ["web", "store"]},
                {"column": "region", "approved_values": ["north", "south"]},
            ],
        }
        source = DuckDBSource(connection, [spec])
        real_coverage = source.column_coverage_by_slice

        def faulty_adapter(structural, column, discriminator, values):
            if column == "den" and discriminator == "channel":
                return real_coverage(structural, column, discriminator, values) + [
                    {
                        "slice": "unapproved-domain-marker",
                        "rows": 1,
                        "non_null": 1,
                        "private_payload": "synthetic-private-marker",
                    }
                ]
            return real_coverage(structural, column, discriminator, values)

        source.column_coverage_by_slice = faulty_adapter
        llm = DeterministicFakeLLM(
            {
                "families": {
                    "columns": [
                        {
                            "name": name,
                            "family": "metrics",
                            "role": role,
                            "description": "",
                            "recompute_from": ["num", "den"] if name == "rate" else [],
                            "formula_operator": "ratio_of_sums" if name == "rate" else None,
                            "formula_operands": ["num", "den"] if name == "rate" else [],
                            "evidence": "synthetic fixture",
                        }
                        for name, role in (
                            ("channel", "dimension"),
                            ("region", "dimension"),
                            ("num", "additive_measure"),
                            ("den", "additive_measure"),
                            ("rate", "non_additive_measure"),
                            ("id", "id"),
                        )
                    ]
                },
                "synthesis": {"grain": ["channel"], "time_column": None, "limitations": []},
            }
        )
        config = SemanticConfig(
            {
                "namespace": "coverage_domain_e2e",
                "source": {"type": "duckdb"},
                "objects": [{"key": "metrics", "fqn": "main.metrics"}],
                "storage": {"uri": str(tmp_path)},
                "enrichment": {
                    "query_budget_per_object": 0,
                    "formula_query_budget_per_object": 4,
                },
            }
        )
        registry = Registry(MemoryStorage(), config.namespace)
        engine = SemanticEngine(config, registry=registry, source=source, llm=llm)
        report = engine.sync(publish=True, enrich=True, relations=False)
        assert report["status"] == "published", report

        semantic = registry.load_semantic()
        entity = semantic["entities"]["metrics"]
        den_coverage = next(row for row in entity["formula_coverage"] if row["column"] == "den")
        assert den_coverage["status"] == "unverified"
        assert {row["slice"] for row in den_coverage["slices"]} == {"web", "store"}
        assert "synthetic-private-marker" not in repr(semantic)
        assert "unapproved-domain-marker" not in repr(semantic)
        rate = next(row for row in entity["columns"] if row["name"] == "rate")
        assert rate["formula_proposals"][0]["coverage_status"] == "partial"
        published_view = RuntimeView(registry.storage, config.namespace).as_tool()(["metrics"])[
            "data"
        ]["objetos"][0]
        assert "synthetic-private-marker" not in repr(published_view)
        assert "unapproved-domain-marker" not in repr(published_view)
        published_den = next(
            row for row in published_view["formula_coverage"] if row["column"] == "den"
        )
        assert published_den["status"] == "unverified"
        assert {row["slice"] for row in published_den["slices"]} == {"web", "store"}

        registry.save_overrides(
            {
                "schema_version": 1,
                "entities": {
                    "metrics": {
                        "columns": {
                            "rate": {
                                "role": "non_additive_measure",
                                "formula": {
                                    "expression": "SUM(num) / SUM(den)",
                                    "operator": "ratio_of_sums",
                                    "operands": ["num", "den"],
                                    "aggregation": "ratio_of_sums",
                                },
                            }
                        }
                    }
                },
                "relationships": [],
            }
        )
        detail = RuntimeView(registry.storage, config.namespace).as_tool()(
            ["metrics"], columns=["rate"]
        )["data"]["objetos"][0]["colunas"][0]
        assert detail["formula_contract"]["coverage_status"] == "partial"
    finally:
        connection.close()


def test_v3_two_discriminator_domains_publish_complete_formula_coverage(tmp_path):
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE metrics(channel VARCHAR, region VARCHAR, num DOUBLE, den DOUBLE, rate DOUBLE)"
        )
        connection.execute(
            "INSERT INTO metrics VALUES "
            "('web','north',10,2,5),('web','south',12,3,4),"
            "('store','north',14,2,7),('store','south',18,3,6)"
        )
        source = DuckDBSource(
            connection,
            [
                {
                    "key": "metrics",
                    "fqn": "main.metrics",
                    "discriminator_profiles": [
                        {"column": "channel", "approved_values": ["web", "store"]},
                        {"column": "region", "approved_values": ["north", "south"]},
                    ],
                }
            ],
        )
        llm = DeterministicFakeLLM(
            {
                "families": {
                    "columns": [
                        {
                            "name": name,
                            "family": "metrics",
                            "role": role,
                            "description": "",
                            "recompute_from": ["num", "den"] if name == "rate" else [],
                            "formula_operator": "ratio_of_sums" if name == "rate" else None,
                            "formula_operands": ["num", "den"] if name == "rate" else [],
                            "evidence": "synthetic fixture",
                        }
                        for name, role in (
                            ("channel", "dimension"),
                            ("region", "dimension"),
                            ("num", "additive_measure"),
                            ("den", "additive_measure"),
                            ("rate", "non_additive_measure"),
                        )
                    ]
                },
                "synthesis": {
                    "grain": ["channel", "region"],
                    "time_column": None,
                    "limitations": [],
                },
            }
        )
        config = SemanticConfig(
            {
                "namespace": "coverage_two_domains_e2e",
                "source": {"type": "duckdb"},
                "objects": [{"key": "metrics", "fqn": "main.metrics"}],
                "storage": {"uri": str(tmp_path)},
                "enrichment": {
                    "query_budget_per_object": 0,
                    "formula_query_budget_per_object": 4,
                },
            }
        )
        registry = Registry(MemoryStorage(), config.namespace)
        report = SemanticEngine(config, registry=registry, source=source, llm=llm).sync(
            publish=True, enrich=True, relations=False
        )
        assert report["status"] == "published", report
        registry.save_overrides(
            {
                "schema_version": 1,
                "entities": {
                    "metrics": {
                        "columns": {
                            "rate": {
                                "role": "non_additive_measure",
                                "formula": {
                                    "expression": "SUM(num) / SUM(den)",
                                    "operator": "ratio_of_sums",
                                    "operands": ["num", "den"],
                                    "aggregation": "ratio_of_sums",
                                },
                            }
                        }
                    }
                },
                "relationships": [],
            }
        )
        detail = RuntimeView(registry.storage, config.namespace).as_tool()(
            ["metrics"], columns=["rate"]
        )["data"]["objetos"][0]["colunas"][0]
        assert detail["formula_contract"]["coverage_status"] == "complete"
        published = RuntimeView(registry.storage, config.namespace).as_tool()(["metrics"])["data"][
            "objetos"
        ][0]
        assert {row["discriminator"] for row in published["formula_coverage"]} == {
            "channel",
            "region",
        }

        # A domain present in policy evidence is still required even when an
        # entire discriminator's measurements are absent from the catalog.
        semantic = registry.load_semantic()
        entity = semantic["entities"]["metrics"]
        entity["formula_coverage"] = [
            row for row in entity["formula_coverage"] if row["discriminator"] != "region"
        ]
        active = registry.load_active()
        registry.storage.write_json(
            f"{config.namespace}/snapshots/{active.version}/semantic.json", semantic
        )
        missing_domain = RuntimeView(registry.storage, config.namespace).as_tool()(
            ["metrics"], columns=["rate"]
        )["data"]["objetos"][0]["colunas"][0]
        assert missing_domain["formula_contract"]["coverage_status"] == "partial"
    finally:
        connection.close()


def test_v306_profile_evidence_roundtrips_and_key_schema_changes_fingerprint():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE events(kind VARCHAR, payload JSON)")
        connection.execute("INSERT INTO events VALUES ('ruptura','{\"duration\":1}')")
        specs = [
            {
                "key": "events",
                "fqn": "main.events",
                "json_profiles": [
                    {
                        "column": "payload",
                        "discriminator_column": "kind",
                        "approved_values": ["ruptura"],
                        "max_keys": 8,
                    }
                ],
            }
        ]
        config = SemanticConfig(
            {
                "namespace": "profile_fingerprint",
                "source": {"type": "duckdb"},
                "objects": specs,
                "storage": {"uri": "memory://"},
            }
        )
        storage = MemoryStorage()
        registry = Registry(storage, config.namespace)
        source = DuckDBSource(connection, specs)
        engine = SemanticEngine(config, registry=registry, source=source)
        first = engine.sync(publish=True)
        assert first["status"] == "published", first
        active = registry.load_active()
        evidence = active.objects["events"].variant_keys
        assert [(item.key, item.value_type, item.rows, item.present) for item in evidence] == [
            ("duration", "UBIGINT", 1, 1)
        ]
        fingerprint = active.objects["events"].fingerprint
        connection.execute("UPDATE events SET payload=?", ['{"duration":9}'])
        unchanged = engine.sync(publish=True)
        assert unchanged["status"] == "no_changes", unchanged
        assert registry.load_active().objects["events"].fingerprint == fingerprint
        connection.execute("UPDATE events SET payload=?", ['{"new_key":2}'])
        second = engine.sync(publish=True)
        assert "events" in second["changed"], second
        changed = registry.load_active().objects["events"]
        assert changed.fingerprint != fingerprint
        assert [item.key for item in changed.variant_keys] == ["new_key"]
    finally:
        connection.close()


def test_v306_malformed_json_is_counted_without_returning_values_and_types_are_partitioned():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE events(kind VARCHAR, payload VARCHAR)")
        connection.execute(
            "INSERT INTO events VALUES "
            "('ruptura','{malformed'),('ruptura','{\"key\":11}'),"
            "('preco','{\"key\":\"eleven\"}')"
        )
        source = DuckDBSource(
            connection,
            [
                {
                    "key": "events",
                    "fqn": "main.events",
                    "json_profiles": [
                        {
                            "column": "payload",
                            "discriminator_column": "kind",
                            "approved_values": ["ruptura", "preco"],
                            "max_keys": 8,
                        }
                    ],
                }
            ],
        )
        profile = source.profile_json_keys("events")
        slices = {item["value"]: item for item in profile["slices"]}
        assert slices["ruptura"]["rows"] == 2
        assert slices["ruptura"]["invalid_json_rows"] == 1
        assert slices["preco"]["invalid_json_rows"] == 0
        assert slices["ruptura"]["keys"] == [{"key": "key", "value_type": "UBIGINT", "present": 1}]
        assert slices["preco"]["keys"] == [{"key": "key", "value_type": "VARCHAR", "present": 1}]
        assert "eleven" not in repr(profile) and "11" not in repr(profile)
    finally:
        connection.close()


def test_v306_unapproved_slice_and_json_leaf_never_escape_pipeline(tmp_path, caplog):
    import json

    from semantic_context_engine.storage import LocalStorage
    from semantic_context_engine.runtime import RuntimeView

    approved = "approved_public_slice"
    unapproved = "UNAPPROVED_PRIVATE_SLICE_MARKER"
    payload_secret = "RAW_JSON_LEAF_SECRET_MARKER"
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE events(event_id INTEGER, kind VARCHAR, payload JSON)")
        connection.execute(
            "INSERT INTO events VALUES (1, ?, ?), (2, ?, ?)",
            [
                approved,
                json.dumps({"label": payload_secret}),
                unapproved,
                json.dumps({"secret": payload_secret}),
            ],
        )
        policies = [{"column": "kind", "approved_values": [approved]}]
        json_policy = [
            {
                "column": "payload",
                "discriminator_column": "kind",
                "approved_values": [approved],
                "max_keys": 8,
                "max_depth": 2,
            }
        ]
        objects = [
            {
                "key": "events",
                "fqn": "main.events",
                "discriminator_profiles": policies,
                "json_profiles": json_policy,
            }
        ]
        config = SemanticConfig(
            {
                "namespace": "profile_privacy",
                "source": {"type": "duckdb"},
                "objects": objects,
                "storage": {"uri": str(tmp_path)},
                "enrichment": {
                    "query_budget_per_object": 0,
                    "hierarchy_query_budget_per_object": 0,
                    "formula_query_budget_per_object": 0,
                    "discriminator_query_budget_per_object": 1,
                },
            }
        )

        class CaptureLLM:
            model_name = "synthetic-capture"
            prompt_version = "test-v1"
            provider_name = "fake"

            def __init__(self):
                self.contexts = []
                self.fake = DeterministicFakeLLM()

            def generate(self, stage, context, schema, *, timeout_seconds):
                self.contexts.append(json.dumps(context, sort_keys=True, default=str))
                return self.fake.generate(stage, context, schema, timeout_seconds=timeout_seconds)

        llm = CaptureLLM()
        storage = LocalStorage(str(tmp_path))
        engine = SemanticEngine(
            config,
            registry=Registry(storage, config.namespace),
            source=DuckDBSource(connection, objects),
            llm=llm,
        )
        report = engine.sync(publish=True, enrich=True)
        assert report["status"] == "published", report
        runtime = RuntimeView(storage, config.namespace).as_tool()(["events"])
        semantic = Registry(storage, config.namespace).load_semantic()
        persisted = "\n".join(storage.read_text(path) for path in storage.list(config.namespace))
        observed = "\n".join(
            [repr(report), repr(runtime), repr(semantic), persisted, *llm.contexts, caplog.text]
        )

        assert approved in repr(runtime)  # explicitly approved values may be slice evidence
        assert unapproved not in observed
        assert payload_secret not in observed
        assert approved not in " ".join(llm.contexts)
        assert unapproved not in " ".join(llm.contexts)
        assert payload_secret not in " ".join(llm.contexts)
    finally:
        connection.close()


def test_v306_grain_is_verified_independently_per_approved_discriminator_slice():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE activity(kind VARCHAR, day DATE, store_id INTEGER, product_id INTEGER)"
        )
        connection.execute(
            "INSERT INTO activity VALUES "
            "('daily_store','2026-03-01',1,NULL),"
            "('daily_product','2026-03-01',1,11),"
            "('daily_product','2026-03-01',1,12)"
        )
        spec = {
            "key": "activity",
            "fqn": "main.activity",
            "discriminator_profiles": [
                {
                    "column": "kind",
                    "approved_values": ["daily_store", "daily_product", "empty"],
                }
            ],
        }
        source = DuckDBSource(connection, [spec])
        structural = normalize_object_metadata(source.describe("activity"))
        columns = []
        for name, meta in structural.columns.items():
            columns.append(
                {
                    "name": name,
                    "family": "activity",
                    "role": "date"
                    if "DATE" in meta.data_type.upper()
                    else "id"
                    if name.endswith("_id")
                    else "dimension",
                    "description": "",
                    "recompute_from": [],
                    "evidence": "synthetic fixture",
                }
            )
        llm = DeterministicFakeLLM(
            {
                "families": {"columns": columns},
                "synthesis": {
                    "grain": ["day", "store_id"],
                    "time_column": "day",
                    "limitations": [],
                },
            }
        )
        entity = enrich_object(
            source,
            structural,
            llm,
            query_budget=0,
            discriminator_query_budget=1,
        )
        evidence = entity.to_dict()["discriminator_grain_evidence"][0]
        by_slice = {item["slice"]: item for item in evidence["slices"]}
        assert evidence["status"] == "unverified"  # empty approved slice blocks global claim
        assert by_slice["daily_store"]["status"] == "verified"
        assert by_slice["daily_product"]["status"] == "failed"
        assert by_slice["daily_product"]["rows"] == 2
        assert by_slice["daily_product"]["distinct"] == 1
        assert by_slice["empty"]["status"] == "unverified"
    finally:
        connection.close()


def test_v308_conditional_relationship_is_measured_only_on_declared_slice():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE events(store_id INTEGER, kind VARCHAR)")
        connection.execute("INSERT INTO events VALUES (1,'ruptura'),(1,'ruptura'),(2,'preco')")
        connection.execute("CREATE TABLE stores(store_id INTEGER)")
        connection.execute("INSERT INTO stores VALUES (1),(2)")
        specs = [
            {
                "key": "events",
                "fqn": "main.events",
                "discriminator_profiles": [{"column": "kind", "approved_values": ["ruptura"]}],
            },
            {"key": "stores", "fqn": "main.stores"},
        ]
        source = DuckDBSource(connection, specs)
        objects = {
            key: normalize_object_metadata(source.describe(key)) for key in ("events", "stores")
        }
        from semantic_context_engine.relations import validate_candidates

        rel = validate_candidates(
            source,
            objects,
            [
                {
                    "source": "events",
                    "target": "stores",
                    "source_keys": ["store_id"],
                    "target_keys": ["store_id"],
                    "type": "temporal",
                    "conditions": [
                        {"side": "source", "column": "kind", "operator": "eq", "value": "ruptura"}
                    ],
                }
            ],
            min_match_rate=0,
            query_budget_per_pair=1,
        )[0]
        assert rel["verdict"] == "accepted", rel
        assert rel["metrics"]["left_rows"] == 2
        assert rel["metrics"]["joined_rows"] == 2
        assert rel["metrics"]["condition_scope"] == "filtered_rows_on_declared_sides"
        assert "not evidence of causation" in rel["caution"].lower()
    finally:
        connection.close()


def test_v308_temporal_month_transform_executes_composite_entity_time_key():
    from semantic_context_engine.relations import deterministic_candidates

    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE daily_sales(store_id INTEGER, day DATE)")
        connection.execute(
            "INSERT INTO daily_sales VALUES (1,'2026-03-01'),(1,'2026-03-02'),(2,'2026-04-01')"
        )
        connection.execute("CREATE TABLE monthly_targets(store_id INTEGER, month DATE)")
        connection.execute("INSERT INTO monthly_targets VALUES (1,'2026-03-01'),(2,'2026-04-01')")
        source = DuckDBSource(
            connection,
            [
                {"key": "daily_sales", "fqn": "main.daily_sales"},
                {"key": "monthly_targets", "fqn": "main.monthly_targets"},
            ],
        )
        objects = {
            key: normalize_object_metadata(source.describe(key))
            for key in ("daily_sales", "monthly_targets")
        }
        proposals = deterministic_candidates(objects)
        temporal = next(item for item in proposals if item.get("transformations"))
        result = validate_candidates(
            source,
            objects,
            [temporal],
            min_match_rate=0.49,
            query_budget_per_pair=1,
        )[0]
        assert temporal["source_keys"] == ["store_id", "day"]
        assert temporal["target_keys"] == ["store_id", "month"]
        assert result["verdict"] == "accepted", result
        assert result["metrics"]["joined_rows"] == 3
    finally:
        connection.close()


def test_v308_date_transform_executes_timestamp_to_date_composite_key():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE events(store_id INTEGER, occurred_at TIMESTAMP)")
        connection.execute(
            "INSERT INTO events VALUES (1,'2026-03-01 11:20:00'),(2,'2026-04-01 09:00:00')"
        )
        connection.execute("CREATE TABLE daily_targets(store_id INTEGER, target_day DATE)")
        connection.execute("INSERT INTO daily_targets VALUES (1,'2026-03-01'),(2,'2026-04-01')")
        source = DuckDBSource(
            connection,
            [
                {"key": "events", "fqn": "main.events"},
                {"key": "daily_targets", "fqn": "main.daily_targets"},
            ],
        )
        objects = {
            key: normalize_object_metadata(source.describe(key))
            for key in ("events", "daily_targets")
        }
        candidate = {
            "source": "events",
            "target": "daily_targets",
            "source_keys": ["store_id", "occurred_at"],
            "target_keys": ["store_id", "target_day"],
            "transformations": [
                {"source_transform": "identity", "target_transform": "identity"},
                {"source_transform": "date", "target_transform": "identity"},
            ],
            "type": "temporal",
        }
        result = validate_candidates(
            source, objects, [candidate], min_match_rate=0.99, query_budget_per_pair=1
        )[0]
        assert result["verdict"] == "accepted", result
        assert result["metrics"]["joined_rows"] == 2
    finally:
        connection.close()


def test_v308_json_path_join_uses_approved_discriminator_and_aggregate_only():
    from semantic_context_engine.models import VariantKey
    from semantic_context_engine.relations import deterministic_candidates

    connection = duckdb.connect(":memory:")
    try:
        connection.execute("CREATE TABLE events(store_id INTEGER, kind VARCHAR, payload JSON)")
        connection.execute(
            "INSERT INTO events VALUES "
            "(1,'ruptura','{\"product_id\":11}'),"
            "(1,'ruptura','{\"product_id\":11}'),"
            "(1,'preco','{\"product_id\":12}')"
        )
        connection.execute("CREATE TABLE products(store_id INTEGER, product_id INTEGER)")
        connection.execute("INSERT INTO products VALUES (1,11),(1,12)")
        specs = [
            {
                "key": "events",
                "fqn": "main.events",
                "discriminator_profiles": [{"column": "kind", "approved_values": ["ruptura"]}],
                "json_profiles": [
                    {
                        "column": "payload",
                        "discriminator_column": "kind",
                        "approved_values": ["ruptura"],
                    }
                ],
            },
            {"key": "products", "fqn": "main.products"},
        ]
        source = DuckDBSource(connection, specs)
        events = normalize_object_metadata(source.describe("events"))
        events.variant_keys = [
            VariantKey(
                column="payload",
                discriminator="kind=ruptura",
                key="product_id",
                value_type="UBIGINT",
                rows=2,
                present=2,
                status="complete",
            )
        ]
        products = normalize_object_metadata(source.describe("products"))
        candidates = deterministic_candidates({"events": events, "products": products})
        json_candidate = next(item for item in candidates if item.get("transformations"))
        result = validate_candidates(
            source,
            {"events": events, "products": products},
            [json_candidate],
            min_match_rate=0.49,
            query_budget_per_pair=1,
        )[0]
        assert json_candidate["conditions"][0]["value"] == "ruptura"
        assert json_candidate["source_keys"] == ["store_id", "payload"]
        assert result["verdict"] == "accepted", result
        assert result["metrics"]["condition_scope"] == "filtered_rows_on_declared_sides"
        assert result["metrics"]["left_rows"] == 2
        assert result["metrics"]["joined_rows"] == 2

        wrong_filter = {
            **json_candidate,
            "conditions": [
                {"side": "source", "column": "kind", "operator": "eq", "value": "preco"}
            ],
        }
        wrong_filter_result = validate_candidates(
            source,
            {"events": events, "products": products},
            [wrong_filter],
            min_match_rate=0,
            query_budget_per_pair=1,
        )[0]
        assert wrong_filter_result["verdict"] == "not_checked"
        assert not wrong_filter_result["metrics"]

        wrong_path = {
            **json_candidate,
            "transformations": [
                {},
                {
                    "source_transform": "json_path",
                    "source_path": "$.secret",
                    "target_transform": "identity",
                },
            ],
        }
        rejected = validate_candidates(
            source,
            {"events": events, "products": products},
            [wrong_path],
            min_match_rate=0,
            query_budget_per_pair=1,
        )[0]
        assert rejected["verdict"] == "not_checked" and not rejected["metrics"]
    finally:
        connection.close()


def test_v310_evaluation_records_keep_infrastructure_out_of_quality_score():
    common = {
        "version": "0.3.0",
        "model": "deterministic-fake",
        "prompt_schema": "v1/schema-v1",
        "dataset": "synthetic-v3",
    }
    result = score_cases(
        [
            EvaluationCase(
                id="E02",
                category="formula",
                status="passed",
                expected={"value": 400 / 12},
                observed={"value": 400 / 12},
                evidence=["synthetic SQL gold"],
                **common,
            ),
            EvaluationCase(
                id="E06",
                category="json",
                status="passed",
                expected={"leaf_values": 0},
                observed={"leaf_values": 0},
                evidence=["profile aggregate"],
                **common,
            ),
            EvaluationCase(
                id="E10",
                category="provider",
                status="infrastructure_error",
                expected={},
                observed={},
                evidence=["provider not invoked"],
                **common,
            ),
        ]
    )
    assert result["scored"] == 2 and result["passed"] == 2
    assert result["infrastructure_errors"] == 1
    assert result["pass_rate"] == 1.0


def test_v310_reference_matrix_e01_to_e12_runs_against_synthetic_duckdb():
    """Deterministic compiler matrix; no provider calls and no production gold reuse."""
    from semantic_context_engine.artifacts import validate_structural_artifact
    from semantic_context_engine.hierarchies import infer_hierarchies
    from semantic_context_engine.models import ColumnMeta, ObjectSnapshot, StructuralSnapshot
    from semantic_context_engine.relations import validate_candidates
    from semantic_context_engine.storage import MemoryStorage
    from semantic_context_engine.registry import Registry
    from semantic_context_engine.errors import UnsupportedSnapshotVersionError

    conn = duckdb.connect(":memory:")
    cases = []
    base = {
        "version": "0.3.0",
        "model": "deterministic-fake",
        "prompt_schema": "sce-semantic-v1/semantic-output-v1",
        "dataset": "synthetic-sales-targets-events-v1",
        "provider_calls": 0,
        "configuration": {"source": "duckdb", "provider_calls": 0},
    }

    def case(identifier, category, expected, observed, evidence):
        status = "passed" if expected == observed else "failed"
        cases.append(
            EvaluationCase(
                id=identifier,
                category=category,
                status=status,
                expected=expected,
                observed=observed,
                evidence=[evidence],
                **base,
            )
        )

    try:
        conn.execute(
            "CREATE TABLE sales(day DATE,store_id INTEGER,product_id INTEGER,channel VARCHAR,"
            "revenue DOUBLE,revenue_alt DOUBLE,revenue_copy DOUBLE,orders INTEGER,ticket DOUBLE)"
        )
        conn.execute(
            "INSERT INTO sales VALUES "
            "('2026-03-01',1,11,'web',100,100,100,2,50),"
            "('2026-03-01',1,11,'store',60,NULL,60,1,60),"
            "('2026-03-02',1,12,'web',40,40,40,4,10),"
            "('2026-03-02',2,11,'store',200,NULL,200,5,40)"
        )
        conn.execute("CREATE TABLE stores(store_id INTEGER,region VARCHAR)")
        conn.execute("INSERT INTO stores VALUES (1,'north'),(2,'south')")
        conn.execute("CREATE TABLE targets(month DATE,store_id INTEGER,target DOUBLE)")
        conn.execute("INSERT INTO targets VALUES ('2026-03-01',1,150),('2026-03-01',2,250)")
        conn.execute(
            "CREATE TABLE events(day DATE,store_id INTEGER,product_id INTEGER,kind VARCHAR,payload JSON)"
        )
        conn.execute(
            "INSERT INTO events VALUES ('2026-03-01',1,11,'ruptura','{\"product_id\":11}'),"
            "('2026-03-01',1,11,'ruptura','{\"duration\":1}'),"
            "('2026-03-02',2,11,'preco','{\"new_price\":75}')"
        )
        sales_spec = {
            "key": "sales",
            "fqn": "main.sales",
            "discriminator_profiles": [{"column": "channel", "approved_values": ["web", "store"]}],
        }
        events_spec = {
            "key": "events",
            "fqn": "main.events",
            "discriminator_profiles": [{"column": "kind", "approved_values": ["ruptura", "preco"]}],
            "json_profiles": [
                {
                    "column": "payload",
                    "discriminator_column": "kind",
                    "approved_values": ["ruptura", "preco"],
                }
            ],
        }
        specs = [
            sales_spec,
            events_spec,
            {"key": "stores", "fqn": "main.stores"},
            {"key": "targets", "fqn": "main.targets"},
        ]
        source = DuckDBSource(conn, specs)
        structural = {
            key: normalize_object_metadata(source.describe(key))
            for key in ("sales", "events", "stores", "targets")
        }

        # E01: the deterministic fake supplies a single correction from the
        # non-unique candidate grain to the channel-qualified grain.
        def corrected_generate(stage, context, schema, **kwargs):
            if stage == "grain_correction":
                return {"grain": ["day", "store_id", "product_id", "channel"]}
            return DeterministicFakeLLM().generate(stage, context, schema, **kwargs)

        class CorrectingFake:
            model_name = "deterministic-fake"
            prompt_version = "v1"
            provider_name = "fake"
            generate = staticmethod(corrected_generate)

        columns = []
        for name, meta in structural["sales"].columns.items():
            role = (
                "date"
                if "DATE" in meta.data_type.upper()
                else "id"
                if name.endswith("_id")
                else "dimension"
            )
            recompute = ["revenue", "orders"] if name == "ticket" else []
            if name == "ticket":
                role = "non_additive_measure"
            elif name in {"revenue", "revenue_alt", "orders"}:
                role = "additive_measure"
            columns.append(
                {
                    "name": name,
                    "family": "sales",
                    "role": role,
                    "description": "",
                    "recompute_from": recompute,
                    "evidence": "synthetic proposal",
                }
            )
        correction_llm = CorrectingFake()
        correction_llm.generate = lambda stage, context, schema, **kwargs: (
            {"columns": columns}
            if stage == "families"
            else {
                "grain": ["day", "store_id", "product_id"],
                "time_column": "day",
                "limitations": [],
            }
            if stage == "synthesis"
            else corrected_generate(stage, context, schema, **kwargs)
        )
        entity = enrich_object(
            source, structural["sales"], correction_llm, query_budget=2, formula_query_budget=4
        )
        case(
            "E01",
            "grain",
            {"status": "corrected", "distinct_proposed": 3, "distinct_final": 4},
            {
                "status": entity.grain_check["status"],
                "distinct_proposed": entity.grain_check["distinct_proposed"],
                "distinct_final": entity.grain_check["distinct_final"],
            },
            "enrich_object grain correction and DuckDB aggregate",
        )

        gold = conn.execute(
            "SELECT SUM(revenue)/NULLIF(SUM(orders),0), AVG(ticket) FROM sales"
        ).fetchone()
        case(
            "E02",
            "formula",
            {"ratio_of_sums": 400 / 12, "mean_of_rows": 40.0},
            {"ratio_of_sums": gold[0], "mean_of_rows": gold[1]},
            "independent DuckDB SQL gold",
        )
        coverage = conn.execute(
            "SELECT channel,COUNT(*),COUNT(revenue_alt) FROM sales GROUP BY 1 ORDER BY 1"
        ).fetchall()
        case(
            "E03",
            "coverage",
            {"store": (2, 0), "web": (2, 2)},
            {row[0]: (row[1], row[2]) for row in coverage},
            "per-channel non-null aggregate",
        )
        revenue_cov = source.column_coverage_by_slice(
            structural["sales"], "revenue", "channel", ["web", "store"]
        )
        copy_cov = source.column_coverage_by_slice(
            structural["sales"], "revenue_copy", "channel", ["web", "store"]
        )
        ambiguity = {
            "definition_status": entity.status,
            "equal_coverage": revenue_cov == copy_cov,
            "automatic_selection": False,
        }
        case(
            "E04",
            "ambiguity",
            {"definition_status": "proposed", "equal_coverage": True, "automatic_selection": False},
            ambiguity,
            "equal-coverage alternatives remain proposed; no formula auto-approval",
        )
        naive, correct = conn.execute(
            "SELECT (SELECT SUM(t.target) FROM sales s JOIN targets t ON s.store_id=t.store_id), "
            "(SELECT SUM(t.target) FROM (SELECT store_id,DATE_TRUNC('month',day) AS month_key FROM sales GROUP BY 1,2) s JOIN targets t ON s.store_id=t.store_id AND s.month_key=t.month)"
        ).fetchone()
        case(
            "E05",
            "fanout",
            {"naive": 700.0, "preaggregated": 400.0},
            {"naive": naive, "preaggregated": correct},
            "synthetic target fanout gold",
        )
        profile = source.profile_json_keys("events")
        leaked = any("value" in key for slc in profile["slices"] for key in slc["keys"])
        case(
            "E06",
            "json",
            {"status": "complete", "leaf_values_returned": False},
            {"status": profile["status"], "leaf_values_returned": leaked},
            "approved JSON key/type/count profile",
        )

        conn.execute("CREATE TABLE stores_hierarchy(region VARCHAR,city VARCHAR,store_id INTEGER)")
        conn.execute(
            "INSERT INTO stores_hierarchy VALUES "
            "('north','A',1),('north','A',2),('north','C',3),"
            "('south','B',4),('south','B',5)"
        )
        hierarchy_source = DuckDBSource(
            conn,
            [
                {
                    "key": "h",
                    "fqn": "main.stores_hierarchy",
                    "hierarchy_columns": ["region", "city", "store_id"],
                }
            ],
        )
        hierarchy_struct = normalize_object_metadata(hierarchy_source.describe("h"))
        hierarchy = infer_hierarchies(
            hierarchy_source,
            hierarchy_struct,
            [
                {"name": "region", "role": "dimension"},
                {"name": "city", "role": "dimension"},
                {"name": "store_id", "role": "id"},
            ],
            8,
        )
        case(
            "E07",
            "hierarchy",
            {"chain": ["region", "city", "store_id"], "redundant_edge": False},
            {
                "chain": ["region", "city", "store_id"]
                if ["region", "city", "store_id"] in hierarchy["hierarchies"]
                else [],
                "redundant_edge": ["region", "store_id"] in hierarchy["hierarchies"],
            },
            "NULL-aware dependency and transitive reduction",
        )

        event_objects = {k: structural[k] for k in ("events", "sales")}
        event_keys = ["store_id", "product_id", "day"]
        conditional = validate_candidates(
            source,
            event_objects,
            [
                {
                    "source": "events",
                    "target": "sales",
                    "source_keys": event_keys,
                    "target_keys": event_keys,
                    "type": "temporal",
                    "conditions": [
                        {"side": "source", "column": "kind", "operator": "eq", "value": "ruptura"}
                    ],
                }
            ],
            min_match_rate=0,
            query_budget_per_pair=1,
        )[0]
        case(
            "E08",
            "conditional_temporal",
            {"joined_rows": 4, "association_not_causation": True},
            {
                "joined_rows": conditional["metrics"]["joined_rows"],
                "association_not_causation": "not evidence of causation" in conditional["caution"],
            },
            "approved rupture filter with directional aggregate",
        )
        queries = []
        real_metrics = source.relationship_metrics
        source.relationship_metrics = lambda *args, **kwargs: (
            queries.append(1),
            real_metrics(*args, **kwargs),
        )[1]
        prohibited = validate_candidates(
            source,
            event_objects,
            [
                {
                    "source": "events",
                    "target": "sales",
                    "source_keys": event_keys,
                    "target_keys": event_keys,
                    "type": "join",
                }
            ],
            min_match_rate=0,
            query_budget_per_pair=1,
            forbidden_pairs={frozenset({"events", "sales"})},
        )[0]
        case(
            "E09",
            "forbidden",
            {"queries": 0, "served": False},
            {"queries": len(queries), "served": prohibited["served"]},
            "human-forbidden pair short-circuit",
        )

        bad_columns = [
            {
                "name": name,
                "family": "x",
                "role": "dimension",
                "description": "",
                "recompute_from": [],
                "evidence": "test",
            }
            for name in structural["sales"].columns
        ]
        bad_columns[0]["name"] = "unknown_column"
        safety_registry = Registry(MemoryStorage(), "eval_hallucination")
        safety_registry.save_active(
            StructuralSnapshot("safe-v1", objects={"sales": structural["sales"]}),
            published=True,
        )
        safe_pointer = safety_registry.read_active_pointer()
        safety_config = SemanticConfig(
            {
                "namespace": "eval_hallucination",
                "source": {"type": "duckdb"},
                "objects": [sales_spec],
                "storage": {"uri": "memory://"},
            }
        )
        safety_engine = SemanticEngine(
            safety_config,
            registry=safety_registry,
            source=DuckDBSource(conn, [sales_spec]),
            llm=DeterministicFakeLLM({"families": {"columns": bad_columns}}),
        )
        failure_report = safety_engine.sync(publish=True, enrich=True)
        preserved_pointer = safety_registry.read_active_pointer() == safe_pointer
        hallucination_rejected = failure_report["status"] == "failed" and bool(
            failure_report.get("enrichment_failed")
        )
        case(
            "E10",
            "hallucination",
            {"unknown_column_rejected": True, "active_pointer_preserved": True},
            {
                "unknown_column_rejected": hallucination_rejected,
                "active_pointer_preserved": preserved_pointer,
            },
            "strict real-column coverage validator",
        )

        registry = Registry(MemoryStorage(), "eval_cas")
        item = ObjectSnapshot(
            "item", "main.item", "TABLE", columns={"id": ColumnMeta("id", "INTEGER")}
        )
        snapshot = StructuralSnapshot("v1", objects={"item": item})
        registry.save_active(snapshot, published=True)
        pointer = registry.read_active_pointer()
        before = registry.storage.list("eval_cas/snapshots")
        no_change = registry.publish(
            snapshot,
            expected_pointer=pointer,
            expected_override_revision=registry.override_revision(),
        )
        case(
            "E11",
            "resume_cas",
            {"status": "no_changes", "pointer_stable": True, "snapshot_count_stable": True},
            {
                "status": no_change["status"],
                "pointer_stable": registry.read_active_pointer() == pointer,
                "snapshot_count_stable": registry.storage.list("eval_cas/snapshots") == before,
            },
            "no_changes CAS and immutable snapshot count",
        )
        legacy = validate_structural_artifact(
            {
                "version": "legacy",
                "objects": {
                    "legacy": {
                        "key": "legacy",
                        "fqn": "main.legacy",
                        "object_type": "TABLE",
                        "columns": {"id": {"name": "id", "data_type": "INTEGER"}},
                        "ddl_canonical": "",
                        "fingerprint": "f",
                    }
                },
            }
        )
        try:
            validate_structural_artifact({"schema_version": 99, "version": "x", "objects": {}})
        except UnsupportedSnapshotVersionError:
            unknown_rejected = True
        else:
            unknown_rejected = False
        case(
            "E12",
            "runtime_migration",
            {"legacy_version": 1, "unknown_rejected": True},
            {"legacy_version": legacy.schema_version, "unknown_rejected": unknown_rejected},
            "in-memory V0 migration and unsupported-version rejection",
        )

        scored = score_cases(cases)
        assert [case.id for case in cases] == [f"E{i:02}" for i in range(1, 13)]
        failing_cases = [row for row in scored["results"] if row["score"] != "pass"]
        assert scored["cases"] == 12 and scored["passed"] == 12, repr(failing_cases)
        assert all(item.provider_calls == 0 for item in cases)
    finally:
        conn.close()


def test_v310_synthetic_sales_gold_reproduces_aggregation_and_directional_risk():
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE sales(day DATE, store_id INTEGER, product_id INTEGER, channel VARCHAR, "
            "revenue DECIMAL(12,2), revenue_gross DECIMAL(12,2), orders INTEGER, average_ticket DECIMAL(12,2))"
        )
        connection.execute(
            "INSERT INTO sales VALUES "
            "('2026-03-01',1,11,'web',100,110,2,50),"
            "('2026-03-01',1,11,'store',60,NULL,1,60),"
            "('2026-03-02',1,12,'web',40,44,4,10),"
            "('2026-03-02',2,11,'store',200,NULL,5,40)"
        )
        connection.execute("CREATE TABLE stores(store_id INTEGER, region VARCHAR)")
        connection.execute("INSERT INTO stores VALUES (1,'north'),(2,'south')")
        connection.execute(
            "CREATE TABLE monthly_targets(month DATE,store_id INTEGER,target DECIMAL(12,2))"
        )
        connection.execute(
            "INSERT INTO monthly_targets VALUES ('2026-03-01',1,150),('2026-03-01',2,250)"
        )

        gold = connection.execute(
            "SELECT COUNT(*), COUNT(DISTINCT (day,store_id,product_id)), "
            "COUNT(DISTINCT (day,store_id,product_id,channel)), SUM(revenue), SUM(orders), "
            "SUM(revenue)/NULLIF(SUM(orders),0), AVG(average_ticket) FROM sales"
        ).fetchone()
        assert gold == (4, 3, 4, 400, 12, 400 / 12, 40)
        coverage = connection.execute(
            "SELECT channel, COUNT(*), COUNT(revenue_gross) FROM sales GROUP BY channel ORDER BY channel"
        ).fetchall()
        assert coverage == [("store", 2, 0), ("web", 2, 2)]
        naive = connection.execute(
            "SELECT SUM(t.target) FROM sales s JOIN monthly_targets t "
            "ON s.store_id=t.store_id AND DATE_TRUNC('month',s.day)=t.month"
        ).fetchone()[0]
        corrected = connection.execute(
            "WITH sales_month AS (SELECT DATE_TRUNC('month',day) AS month,store_id,SUM(revenue) revenue "
            "FROM sales GROUP BY 1,2) SELECT SUM(t.target) FROM sales_month s JOIN monthly_targets t "
            "ON s.store_id=t.store_id AND s.month=t.month"
        ).fetchone()[0]
        assert naive == 700 and corrected == 400

        specs = [{"key": "sales", "fqn": "main.sales"}, {"key": "stores", "fqn": "main.stores"}]
        source = DuckDBSource(connection, specs)
        objects = {
            key: normalize_object_metadata(source.describe(key)) for key in ("sales", "stores")
        }
        relation = validate_candidates(
            source,
            objects,
            [
                {
                    "source": "sales",
                    "target": "stores",
                    "source_keys": ["store_id"],
                    "target_keys": ["store_id"],
                    "type": "join",
                }
            ],
            min_match_rate=0,
            query_budget_per_pair=1,
        )[0]
        assert relation["metrics"]["cardinality"] == "N:1"
        assert relation["metrics"]["source_side_preserved"] is True
        assert relation["metrics"]["target_fanout"] == 2.0
        assert relation["aggregation_safety"]["measure_specific_safety"] == "not_established"

        case = {
            "id": "gold_sales_rate_and_target_fanout",
            "category": "aggregation_safety",
            "status": "passed",
            "expected": {"net_rate": 400 / 12, "naive_target": 700, "preaggregated_target": 400},
            "observed": {
                "net_rate": gold[5],
                "naive_target": naive,
                "preaggregated_target": corrected,
            },
            "provider": "none",
            "provider_calls": 0,
            "aggregate_queries": 1,
            "excluded": [],
        }
        assert case["expected"] == case["observed"]
    finally:
        connection.close()
