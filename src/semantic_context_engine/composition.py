"""Construction helpers for the public engine facade."""

from semantic_context_engine.sources.fake import FakeSource


def compose_components(config, registry=None, source=None):
    """Resolve injected or configured Source and Registry dependencies.

    This is intentionally a construction-only boundary: it does not inspect
    source data or mutate storage. Application-owned connectors remain injected.
    """
    if source is not None:
        resolved_source = source
    elif config.source_type == "fake":
        resolved_source = FakeSource()
    elif config.source_type == "duckdb":
        raise ValueError("DuckDB source requires injection via SemanticEngine(config, source=...) ")
    else:
        raise ValueError(
            f"Source type '{config.source_type}' not supported. "
            "Use 'fake' or inject a custom Source instance via "
            "SemanticEngine(config, source=custom_source)."
        )

    if registry is None:
        uri = getattr(config, "storage_uri", "~/.semantic_context_engine")
        from semantic_context_engine.registry import Registry
        from semantic_context_engine.storage import storage_from_uri

        registry = Registry(storage_from_uri(uri), config.namespace)
    return resolved_source, registry
