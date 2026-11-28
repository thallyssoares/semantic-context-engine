"""Conformance tests for storage backends and registry publication semantics."""

import threading

import pytest

from semantic_context_engine.models import ObjectSnapshot, StructuralSnapshot
from semantic_context_engine.registry import Registry
from semantic_context_engine.storage import (
    LocalStorage,
    MemoryStorage,
    StorageProtocol,
    storage_from_uri,
)


@pytest.fixture(params=["local", "memory"])
def storage(request, tmp_path):
    backend = LocalStorage(str(tmp_path)) if request.param == "local" else MemoryStorage()
    assert isinstance(backend, StorageProtocol)
    return backend


def _snapshot(version):
    return StructuralSnapshot(
        version,
        objects={
            "item": ObjectSnapshot("item", "main.item", "TABLE", fingerprint=version),
        },
    )


def test_storage_contract_and_registry_roundtrip(storage):
    storage.write_json_exclusive("tenant/one.json", {"n": 1})
    assert storage.read_json("tenant/one.json") == {"n": 1}
    with pytest.raises(FileExistsError):
        storage.write_json_exclusive("tenant/one.json", {"n": 2})
    assert storage.compare_and_swap_json("tenant/pointer.json", None, {"version": "a"})
    assert not storage.compare_and_swap_json("tenant/pointer.json", None, {"version": "b"})
    assert storage.list("tenant") == ["tenant/one.json", "tenant/pointer.json"]
    with pytest.raises(ValueError):
        storage.write_json("../outside.json", {})

    registry = Registry(storage, "tenant")
    registry.save_active(_snapshot("v1"), published=True)
    assert registry.load_active().version == "v1"
    registry.publish(_snapshot("v2"))
    assert registry.load_active().version == "v2"
    assert registry.activate_version("v1").version == "v1"


def test_rollback_loses_cleanly_to_concurrent_publication(storage):
    registry = Registry(storage, "rollback_race")
    registry.save_active(_snapshot("v1"), published=True)
    registry.publish(_snapshot("v2"))

    entered, resume = threading.Event(), threading.Event()
    original_load = registry.load_snapshot

    def paused_load(version):
        if version == "v1":
            entered.set()
            assert resume.wait(timeout=5)
        return original_load(version)

    registry.load_snapshot = paused_load
    errors = []

    def rollback():
        try:
            registry.activate_version("v1")
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=rollback)
    worker.start()
    assert entered.wait(timeout=5)
    registry.load_snapshot = original_load
    registry.publish(_snapshot("v3"))
    assert registry.load_active().version == "v3"
    resume.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert len(errors) == 1 and "changed concurrently" in str(errors[0]), errors
    assert registry.load_active().version == "v3"


def test_storage_uri_resolution_is_explicit_and_fails_closed():
    assert isinstance(storage_from_uri("memory://"), MemoryStorage)
    with pytest.raises(ValueError, match="Unsupported storage scheme"):
        storage_from_uri("gs://private-bucket/catalog")
