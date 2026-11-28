"""Real DuckDB source → public sync → immutable registry readback integration."""

from pathlib import Path

import duckdb

from semantic_context_engine.config import SemanticConfig, SemanticEngine
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import LocalStorage
from semantic_context_engine.sources.duckdb import DuckDBSource


def test_duckdb_source_public_sync(tmp_path: Path):
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sales(day DATE, store_id INTEGER, revenue DOUBLE)")
        conn.execute("CREATE TABLE stores(store_id INTEGER, region VARCHAR)")
        conn.execute("CREATE TABLE monthly_targets(month DATE, store_id INTEGER, target DOUBLE)")
        conn.execute("CREATE TABLE events(event_id BIGINT, payload JSON)")
        conn.execute("CREATE TABLE secret_data(token VARCHAR)")
        conn.execute("INSERT INTO sales VALUES ('2026-01-01', 1, 19.5)")
        conn.execute("INSERT INTO stores VALUES (1, 'north')")
        conn.execute("INSERT INTO monthly_targets VALUES ('2026-01-01', 1, 25.0)")
        conn.execute('INSERT INTO events VALUES (7, \'{"kind":"purchase"}\')')
        objects = [
            {"key": "sales", "fqn": "main.sales", "description": "Daily sales"},
            {"key": "stores", "fqn": "main.stores"},
            {"key": "monthly_targets", "fqn": "main.monthly_targets"},
            {"key": "events", "fqn": "main.events"},
        ]
        source = DuckDBSource(conn, objects)
        assert source.allowlist() == ("sales", "stores", "monthly_targets", "events")
        try:
            source.describe("secret_data")
            raise AssertionError("non-allowlisted data must not be described")
        except KeyError:
            pass

        cfg = SemanticConfig(
            {
                "namespace": "duckdb_integration",
                "source": {"type": "duckdb"},
                "objects": objects,
                "storage": {"uri": str(tmp_path)},
            }
        )
        registry = Registry(LocalStorage(str(tmp_path)), cfg.namespace)
        engine = SemanticEngine(cfg, registry=registry, source=source)
        dry = engine.sync(publish=False)
        assert dry.get("status") == "dry_run", dry
        assert registry.load_active() is None, "dry-run must not write an active pointer"
        published = engine.sync(publish=True)
        assert published.get("status") == "published", published
        active = registry.load_active()
        assert set(active.objects) == {"sales", "stores", "monthly_targets", "events"}
        assert active.objects["sales"].columns["revenue"].data_type.upper() == "DOUBLE"
        assert active.objects["events"].columns["payload"].data_type.upper() == "JSON"
        assert "secret_data" not in active.objects
        assert (
            registry.load_active().objects["stores"].columns["region"].data_type.upper()
            == "VARCHAR"
        )
        again = engine.sync(publish=True)
        assert again["status"] == "no_changes", again
        assert again["ddl_unavailable"], (
            "table DDL limitation must remain explicit but non-blocking"
        )
    finally:
        conn.close()


def test_duckdb_short_fqn_ambiguity_fails_closed():
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE TABLE main.sales(main_only INTEGER)")
        conn.execute("ATTACH ':memory:' AS secondary")
        conn.execute("CREATE TABLE secondary.main.sales(secondary_only VARCHAR)")
        source = DuckDBSource(conn, [{"key": "sales", "fqn": "main.sales"}])
        try:
            source.describe("sales")
            raise AssertionError("ambiguous schema.table FQN must fail closed")
        except ValueError as exc:
            assert "Ambiguous DuckDB FQN" in str(exc) and "catalog.schema.name" in str(exc), exc

        catalog = conn.execute("SELECT current_database()").fetchone()[0]
        qualified = DuckDBSource(conn, [{"key": "sales", "fqn": f"{catalog}.main.sales"}]).describe(
            "sales"
        )
        assert set(qualified["columns"]) == {"main_only"}, qualified
    finally:
        conn.close()
