import pytest

from semantic_context_engine.config import SemanticConfig
from semantic_context_engine.engine import SemanticEngine
from semantic_context_engine.errors import (
    ProviderDiagnosticError,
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
    assert raised.value.category == "internal_error"
    assert raised.value.code == "unexpected_provider_error"
    assert SECRET in str(raised.value.__cause__)
    assert SECRET not in str(raised.value)


def test_transport_failure_has_safe_category_and_bounded_attempts():
    class BrokenTransport:
        calls = 0

        def generate(self, stage, context, schema, *, timeout_seconds):
            self.calls += 1
            raise OSError(SECRET)

    provider = BrokenTransport()
    with pytest.raises(ProviderDiagnosticError) as raised:
        _generate(provider, "taxonomy", {}, {})
    assert provider.calls == 2
    assert raised.value.category == "transport_failure"
    assert raised.value.code == "transport_error"
    assert raised.value.attempts == 2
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


def test_retry_succeeds_when_adapter_retry_counter_is_read_only():
    class ReadOnlyRetryProvider:
        calls = 0

        @property
        def retry_count(self):
            return 0

        def generate(self, stage, context, schema, *, timeout_seconds):
            self.calls += 1
            if self.calls == 1:
                raise OSError("temporary synthetic transport failure")
            return {"description": "ok", "synonyms": []}

    provider = ReadOnlyRetryProvider()
    result = _generate(provider, "taxonomy", {}, {})
    assert provider.calls == 2
    assert result["description"] == "ok"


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
    assert raised.value.category == "pydantic_schema_validation_failure"
    assert raised.value.code == "schema_validation_failed"
    assert raised.value.attempts == 2
    assert SECRET not in str(raised.value)


def test_typed_provider_diagnostic_preserves_safe_http_and_attempt_count():
    class Unauthorized:
        calls = 0

        def generate(self, stage, context, schema, *, timeout_seconds):
            self.calls += 1
            raise ProviderDiagnosticError(
                stage,
                "provider_authentication",
                "authentication_rejected",
                retryable=False,
                http_status=401,
            )

    provider = Unauthorized()
    with pytest.raises(ProviderDiagnosticError) as raised:
        _generate(provider, "taxonomy", {}, {})
    assert provider.calls == 1
    assert raised.value.to_diagnostic("object") == {
        "object": "object",
        "stage": "taxonomy",
        "category": "provider_authentication",
        "code": "authentication_rejected",
        "retryable": False,
        "attempts": 1,
        "http_status": 401,
    }


def test_fail_fast_stops_semantic_stage_and_preserves_active_artifacts():
    storage = MemoryStorage()
    objects = [
        {
            "key": f"table_{index}",
            "fqn": f"SYNTHETIC.PUBLIC.TABLE_{index}",
        }
        for index in range(6)
    ]
    warehouse = {
        item["key"]: {
            **item,
            "object_type": "TABLE",
            "description": None,
            "hint": None,
            "table_comment": None,
            "columns": {"ID": "INTEGER", "AMOUNT": "DOUBLE"},
            "ddl_raw": "",
            "dependencies": None,
            "variant_discriminators": None,
        }
        for item in objects
    }
    cfg = SemanticConfig(
        {
            "namespace": "fail-fast-diagnostic",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": objects,
        }
    )
    registry = Registry(storage, cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=FakeSource(warehouse))
    first = engine.sync(publish=True)
    keys_before = storage.list()
    active_before = storage.read_text(f"{cfg.namespace}/active.json")

    class FamiliesFailureLLM:
        calls = []

        def generate(self, stage, context, schema, *, timeout_seconds):
            self.calls.append(stage)
            if stage == "taxonomy":
                return {"description": "Synthetic object metadata", "synonyms": []}
            if stage == "families":
                return {
                    "columns": [
                        {
                            "name": "unapproved-model-column",
                            "family": "measure",
                            "role": "dimension",
                            "description": "synthetic",
                            "recompute_from": [],
                            "evidence": "synthetic",
                        }
                    ]
                }
            raise AssertionError(f"Unexpected stage: {stage}")

    llm = FamiliesFailureLLM()
    engine.enrichment_llm = llm

    report = engine.sync(publish=True, enrich=True, relations=True, fail_fast=True)

    assert first["status"] == "published"
    assert report["status"] == "failed"
    assert llm.calls == ["taxonomy", "families"]
    assert len(report["enrichment_diagnostics"]) == 1
    diagnostic = report["enrichment_diagnostics"][0]
    assert (diagnostic["stage"], diagnostic["category"], diagnostic["code"]) == (
        "families",
        "semantic_validation",
        "unknown_column",
    )
    assert diagnostic["telemetry"]["adapter_invocation_count"] == 2
    events = report["semantic_execution"]["stages"]
    failed_object = next(event["object"] for event in events if event["status"] == "failed")
    assert all(
        event["status"] == "unattempted"
        for event in events
        if event["object"] in {item["key"] for item in objects} and event["object"] != failed_object
    )
    assert {
        (event["stage"], event["status"])
        for event in events
        if event["stage"] in {"relations", "publication"}
    } == {("relations", "skipped"), ("publication", "skipped")}
    assert storage.list() == keys_before
    assert storage.read_text(f"{cfg.namespace}/active.json") == active_before
    assert registry.load_semantic() == {}


def test_non_fail_fast_collects_semantic_diagnostics_without_partial_publish():
    storage = MemoryStorage()
    cfg = SemanticConfig(
        {
            "namespace": "collect-diagnostics",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [
                {"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"},
                {"key": "lojas", "fqn": "DEMO.GOLD.VW_LOJAS"},
            ],
        }
    )
    registry = Registry(storage, cfg.namespace)
    engine = SemanticEngine(cfg, registry=registry, source=FakeSource())
    engine.sync(publish=True)
    keys_before = storage.list()
    llm = DeterministicFakeLLM({"taxonomy": {"description": "", "synonyms": []}})
    engine.enrichment_llm = llm

    report = engine.sync(publish=True, enrich=True)

    assert report["status"] == "failed"
    assert llm.calls == ["taxonomy", "taxonomy"]
    assert len(report["enrichment_diagnostics"]) == 2
    assert storage.list() == keys_before
    assert registry.load_semantic() == {}


@pytest.mark.parametrize(
    ("columns", "expected_code"),
    [
        ([], "missing_columns"),
        (
            [
                {
                    "name": SECRET,
                    "family": "sales",
                    "role": "dimension",
                    "description": "safe",
                    "recompute_from": [],
                    "evidence": "synthetic",
                }
            ],
            "unknown_column",
        ),
        (
            [
                {
                    "name": "DATA",
                    "family": "sales",
                    "role": "dimension",
                    "description": "safe",
                    "recompute_from": [],
                    "evidence": "synthetic",
                },
                {
                    "name": "DATA",
                    "family": "sales",
                    "role": "dimension",
                    "description": "safe",
                    "recompute_from": [],
                    "evidence": "synthetic",
                },
            ],
            "duplicate_column",
        ),
        (
            [
                {
                    "name": "DATA",
                    "family": "",
                    "role": "dimension",
                    "description": "safe",
                    "recompute_from": [],
                    "evidence": "synthetic",
                }
            ],
            "empty_family",
        ),
    ],
)
def test_semantic_diagnostics_classify_invalid_model_candidates(columns, expected_code):
    cfg = SemanticConfig(
        {
            "namespace": "diagnostic-cases",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"}],
        }
    )
    storage = MemoryStorage()
    llm = DeterministicFakeLLM({"families": {"columns": columns}})
    report = SemanticEngine(
        cfg,
        registry=Registry(storage, cfg.namespace),
        source=FakeSource(),
        llm=llm,
    ).sync(enrich=True, fail_fast=True)
    assert report["status"] == "failed"
    diagnostic = report["enrichment_diagnostics"][0]
    assert diagnostic["stage"] == "families"
    assert diagnostic["category"] == "semantic_validation"
    assert diagnostic["code"] == expected_code
    assert SECRET not in repr(report)
    assert "unapproved-model-column" not in repr(report)
    assert "sensitive-role-marker" not in repr(report)
    if expected_code == "missing_columns":
        assert diagnostic["expected_columns"] == 5
        assert diagnostic["classified_columns"] == 0
        assert diagnostic["invalid_count"] == 5


def test_unsupported_family_role_is_rejected_by_schema_without_leaking_value():
    cfg = SemanticConfig(
        {
            "namespace": "role-schema-diagnostic",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"}],
        }
    )
    storage = MemoryStorage()
    llm = DeterministicFakeLLM(
        {
            "families": {
                "columns": [
                    {
                        "name": "DATA",
                        "family": "sales",
                        "role": "sensitive-role-marker",
                        "description": "safe",
                        "recompute_from": [],
                        "evidence": "synthetic",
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
    ).sync(enrich=True, fail_fast=True)

    assert report["status"] == "failed"
    assert llm.calls == ["taxonomy", "families", "families"]
    diagnostic = report["enrichment_diagnostics"][-1]
    assert diagnostic["stage"] == "families"
    assert diagnostic["category"] == "pydantic_schema_validation_failure"
    assert diagnostic["code"] == "schema_validation_failed"
    assert "sensitive-role-marker" not in repr(report)
    assert storage.list() == []


def test_invalid_formula_reference_is_reported_as_semantic_validation():
    cfg = SemanticConfig(
        {
            "namespace": "formula-diagnostic",
            "source": {"type": "fake"},
            "storage": {"uri": "memory://"},
            "objects": [{"key": "vendas_diarias", "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS"}],
        }
    )
    columns = []
    for name in FakeSource().describe("vendas_diarias")["columns"]:
        is_date = name == "DATA"
        is_id = name.endswith("_ID")
        columns.append(
            {
                "name": name,
                "family": "sales",
                "role": "date" if is_date else "id" if is_id else "additive_measure",
                "description": "synthetic",
                "recompute_from": ["not-a-known-column"] if name == "RECEITA" else [],
                "evidence": "synthetic metadata",
            }
        )
    report = SemanticEngine(
        cfg,
        registry=Registry(MemoryStorage(), cfg.namespace),
        source=FakeSource(),
        llm=DeterministicFakeLLM({"families": {"columns": columns}}),
    ).sync(enrich=True, fail_fast=True)
    diagnostic = report["enrichment_diagnostics"][0]
    assert (diagnostic["category"], diagnostic["code"]) == (
        "semantic_validation",
        "invalid_formula_reference",
    )
    assert diagnostic["columns"] == ["RECEITA"]
    assert "not-a-known-column" not in repr(report)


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
