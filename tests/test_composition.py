from semantic_context_engine.composition import compose_components
from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.fake import FakeSource
from semantic_context_engine.storage import LocalStorage


def test_composition_preserves_injected_source_and_registry():
    config = SemanticConfig(
        {
            "namespace": "composition",
            "source": {"type": "fake"},
            "objects": [{"key": "x", "fqn": "DEMO.X"}],
            "storage": {"uri": "/tmp/composition-test"},
        }
    )
    source = FakeSource()
    registry = Registry(LocalStorage("/tmp/composition-test"), config.namespace)
    actual_source, actual_registry = compose_components(config, registry=registry, source=source)
    assert actual_source is source
    assert actual_registry is registry


def test_composition_fails_closed_when_duckdb_source_is_not_injected():
    config = SemanticConfig(
        {
            "namespace": "composition",
            "source": {"type": "duckdb"},
            "objects": [{"key": "x", "fqn": "DEMO.X"}],
            "storage": {"uri": "/tmp/composition-test"},
        }
    )
    try:
        compose_components(config)
    except ValueError as exc:
        assert "requires injection" in str(exc)
    else:
        raise AssertionError("DuckDB config without an injected source must fail")
