from semantic_context_engine import SemanticEngine as PublicEngine
from semantic_context_engine.config import (
    SemanticConfig,
    SemanticEngine as ConfigEngine,
)
from semantic_context_engine.engine import SemanticEngine
from semantic_context_engine.compiler import StructuralCompiler
from semantic_context_engine.pipeline import RelationPipeline, SemanticPipeline
from semantic_context_engine.sources.fake import FakeSource
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import MemoryStorage


def test_engine_module_is_canonical_and_old_config_import_is_compatibility_alias():
    assert PublicEngine is SemanticEngine
    assert ConfigEngine is SemanticEngine
    assert SemanticEngine.__module__ == "semantic_context_engine.engine"


def test_stages_have_explicit_dependencies_without_engine_attribute_forwarding():
    config = SemanticConfig(
        {
            "namespace": "stage-contract",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": "item", "fqn": "main.item"}],
        }
    )
    source = FakeSource()
    registry = Registry(MemoryStorage(), config.namespace)
    factories = dict(
        failure_report=lambda message: {"status": "failed", "message": message},
        first_sync_report=lambda candidate, publish: {},
        subsequent_sync_report=lambda baseline, candidate, publish: {},
    )
    compiler = StructuralCompiler(config=config, source=source, registry=registry, **factories)
    semantic = SemanticPipeline(config=config, source=source, llm=None)
    relations = RelationPipeline(config=config, source=source, llm=None)
    assert (compiler.config, compiler.source, compiler.registry) == (
        config,
        source,
        registry,
    )
    assert (semantic.config, semantic.source, semantic.llm) == (config, source, None)
    assert (relations.config, relations.source, relations.llm) == (config, source, None)
    assert not hasattr(compiler, "engine")
    assert not hasattr(semantic, "engine")
    assert not hasattr(relations, "engine")
    assert not hasattr(compiler, "__getattr__")
    assert not hasattr(semantic, "__getattr__")
    assert not hasattr(relations, "__getattr__")
