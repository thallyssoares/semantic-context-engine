import pytest

from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.engine import SemanticEngine
from semantic_context_engine.errors import (
    ProviderError,
    SourceError,
    StorageError,
)
from semantic_context_engine.enrichment import DeterministicFakeLLM, _generate
from semantic_context_engine.registry import Registry
from semantic_context_engine.runtime import RuntimeView
from semantic_context_engine.storage import MemoryStorage
from semantic_context_engine.sources.fake import FakeSource


SECRET = "credential=private-value"


def _config(namespace):
    return SemanticConfig(
        {
            "namespace": namespace,
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": "vendas_diarias", "fqn": "analytics.vendas_diarias"}],
        }
    )


def test_source_failure_is_chained_internally_and_sanitized_in_failed_report():
    class BrokenSource(FakeSource):
        def describe_many(self, keys=None):
            raise RuntimeError(SECRET)

    cfg = _config("safe-source")
    report = SemanticEngine(
        cfg, registry=Registry(MemoryStorage(), cfg.namespace), source=BrokenSource()
    ).sync(publish=True)
    assert report["status"] == "failed"
    rendered = repr(report)
    assert SECRET not in rendered
    assert "source_unavailable" in rendered


def test_provider_failure_has_chained_cause_without_exposing_provider_text():
    class BrokenProvider:
        calls = 0

        def generate(self, stage, context, schema, **kwargs):
            self.calls += 1
            raise RuntimeError(SECRET)

    with pytest.raises(ProviderError) as raised:
        provider = BrokenProvider()
        _generate(provider, "taxonomy", {}, {})
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert provider.calls == 2
    assert SECRET in str(raised.value.__cause__)
    assert SECRET not in str(raised.value)


def test_structured_llm_passes_transport_timeout_and_retries_are_bounded():
    class RecoveringProvider:
        def __init__(self):
            self.calls = 0
            self.timeouts = []

        def generate(self, stage, context, schema, *, timeout_seconds):
            self.calls += 1
            self.timeouts.append(timeout_seconds)
            assert "properties" in schema and "description" in schema["properties"]
            if self.calls == 1:
                raise OSError("temporary")
            return {"description": "ok", "synonyms": []}

    provider = RecoveringProvider()
    result = _generate(provider, "taxonomy", {}, {})
    assert result["description"] == "ok"
    assert provider.calls == 2 and provider.timeouts == [30, 30]


def test_structured_llm_retries_malformed_output_then_fails_safely():
    class MalformedProvider:
        calls = 0

        def generate(self, stage, context, schema, *, timeout_seconds):
            self.calls += 1
            return {"description": "secret", "synonyms": [], "unexpected": SECRET}

    provider = MalformedProvider()
    with pytest.raises(ProviderError) as raised:
        _generate(provider, "taxonomy", {}, {})
    assert provider.calls == 2
    assert isinstance(raised.value.__cause__, Exception)
    assert SECRET not in str(raised.value)


def test_storage_failure_becomes_stale_or_unavailable_without_exposing_backend_text():
    class BrokenStorage(MemoryStorage):
        def exists(self, key):
            raise OSError(SECRET)

    view = RuntimeView(BrokenStorage(), "safe-storage", ttl_seconds=0)
    first = view.index()
    assert first == {
        "disponivel": False,
        "motivo": "catalog_unavailable (storage_unavailable)",
    }
    assert SECRET not in repr(first)


def test_storage_boundary_exception_keeps_cause_for_internal_diagnostics():
    class BrokenStorage(MemoryStorage):
        def exists(self, key):
            raise OSError(SECRET)

    registry = Registry(BrokenStorage(), "safe-storage")
    with pytest.raises(StorageError) as raised:
        registry.read_active_pointer()
    assert isinstance(raised.value.__cause__, OSError)


@pytest.mark.parametrize(
    "error,label",
    [
        (SourceError("backend=" + SECRET), "source_unavailable"),
        (StorageError("backend=" + SECRET), "storage_unavailable"),
        (ProviderError("backend=" + SECRET), "provider_failed"),
        (RuntimeError(SECRET), "operation_failed"),
    ],
)
def test_cli_sync_exit_code_and_output_are_sanitized(monkeypatch, tmp_path, capsys, error, label):
    import semantic_context_engine.cli as cli

    (tmp_path / "semantic.yaml").write_text("placeholder", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda _path: object())

    class ExplodingEngine:
        def __init__(self, _config):
            pass

        def sync(self, **_kwargs):
            raise error

    monkeypatch.setattr(cli, "SemanticEngine", ExplodingEngine)
    assert cli.main(["sync"]) == 1
    output = capsys.readouterr().out
    assert '"status": "failed"' in output
    assert f'"sync": "{label}"' in output
    assert SECRET not in output


def test_as_tool_storage_error_is_categorized_without_backend_text():
    class BrokenStorage(MemoryStorage):
        def exists(self, key):
            raise OSError(SECRET)

    view = RuntimeView(BrokenStorage(), "safe-tool", ttl_seconds=0)
    result = view.as_tool()()
    assert result["status"] == "unavailable"
    assert "storage_unavailable" in result["data"]["motivo"]
    assert SECRET not in repr(result)


def test_unsupported_relationship_capability_is_publicly_actionable_and_not_served():
    from semantic_context_engine.models import ColumnMeta, ObjectSnapshot
    from semantic_context_engine.relations import validate_candidates
    from semantic_context_engine.sources.base import SourceCapabilities

    objects = {
        key: ObjectSnapshot(
            key, f"main.{key}", "TABLE", columns={"id": ColumnMeta("id", "INTEGER")}
        )
        for key in ("a", "b")
    }

    class MetadataOnlySource:
        capabilities = SourceCapabilities(relationship_aggregate=False)

    result = validate_candidates(
        MetadataOnlySource(),
        objects,
        [
            {
                "source": "a",
                "target": "b",
                "source_keys": ["id"],
                "target_keys": ["id"],
                "type": "join",
                "origin": "llm",
            }
        ],
        min_match_rate=0,
        query_budget_per_pair=1,
    )[0]
    assert result["verdict"] == "not_checked" and result["served"] is False
    assert result["caution"] == "unsupported_capability"


def test_configuration_error_is_stable_and_does_not_echo_sensitive_input():
    from semantic_context_engine.errors import ConfigurationError, safe_error_label

    cfg = {
        "namespace": "safe-config",
        "source": {"type": SECRET},
        "storage": {"uri": "memory://"},
        "objects": [{"key": "x", "fqn": "main.x"}],
    }
    with pytest.raises(ConfigurationError) as raised:
        SemanticConfig(cfg)
    assert safe_error_label(raised.value) == "invalid_configuration"
    assert SECRET not in str(raised.value)


def test_sync_sanitizes_semantic_validation_errors_derived_from_provider_output():
    storage = MemoryStorage()
    cfg = SemanticConfig(
        {
            "namespace": "provider-validation-boundary",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"}],
        }
    )
    llm = DeterministicFakeLLM(
        {
            "families": {
                "columns": [
                    {
                        "name": SECRET,
                        "family": "sales",
                        "role": "dimension",
                        "description": "",
                        "recompute_from": [],
                        "evidence": "test",
                    }
                ]
            }
        }
    )
    report = SemanticEngine(
        cfg,
        registry=Registry(storage, cfg.namespace),
        source=FakeSource(),
        llm=llm,
    ).sync(enrich=True)
    assert report["status"] == "failed"
    assert report["enrichment_failed"]["vendas_diarias"] == "validation_failed"
    assert SECRET not in repr(report)


def test_sync_reports_invalid_provider_column_as_sanitized_validation_category():
    storage = MemoryStorage()
    cfg = SemanticConfig(
        {
            "namespace": "provider-invalid-column-boundary",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"}],
        }
    )
    llm = DeterministicFakeLLM(
        {
            "families": {
                "columns": [
                    {
                        "name": SECRET,
                        "family": "sales",
                        "role": "dimension",
                        "description": "safe",
                        "recompute_from": [],
                        "evidence": "test",
                    }
                ]
            }
        }
    )
    report = SemanticEngine(
        cfg,
        registry=Registry(storage, cfg.namespace),
        source=FakeSource(),
        llm=llm,
    ).sync(enrich=True)
    assert report["status"] == "failed"
    assert report["enrichment_failed"]["vendas_diarias"] == "validation_failed"
    assert SECRET not in repr(report)


def test_sync_sanitizes_override_storage_failures_in_relationship_report():
    class FailingOverrideRegistry(Registry):
        fail_on_call = 0
        load_calls = 0

        def load_overrides(self):
            self.load_calls += 1
            if self.fail_on_call == self.load_calls:
                raise StorageError(SECRET)
            return super().load_overrides()

    storage = MemoryStorage()
    cfg = SemanticConfig(
        {
            "namespace": "override-read-boundary",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [
                {"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"},
                {"key": "lojas", "fqn": "DEMO.GOLD.VW_LOJAS"},
            ],
        }
    )
    registry = FailingOverrideRegistry(storage, cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=FakeSource(), llm=DeterministicFakeLLM())
    assert engine.sync(publish=True)["status"] == "published"
    registry.save_overrides({"schema_version": 1, "relationships": []})
    registry.load_calls = 0
    registry.fail_on_call = 2  # compiler revision succeeds; pipeline read fails
    report = engine.sync(relations=True)
    assert report["status"] == "failed"
    assert report["failed"]["relations"] == (
        "Could not load relationship overrides (storage_unavailable)"
    )
    assert SECRET not in repr(report)


def test_as_tool_sanitizes_override_storage_exception():
    class BrokenOverrideStorage(MemoryStorage):
        def read_text(self, key):
            raise OSError(SECRET)

    view = RuntimeView(BrokenOverrideStorage(), "safe-override-tool", ttl_seconds=0)
    result = view.as_tool()()
    assert result["status"] == "unavailable"
    assert "storage_unavailable" in result["data"]["motivo"]
    assert SECRET not in repr(result)
