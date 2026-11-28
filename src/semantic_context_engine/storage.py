"""Storage contracts and local/in-memory implementations."""

from __future__ import annotations

import json
import hashlib
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Iterator, Protocol, runtime_checkable
from urllib.parse import unquote, urlparse


@runtime_checkable
class StorageProtocol(Protocol):
    """Namespace-relative storage required by the registry."""

    def exists(self, key: str) -> bool: ...
    def read_json(self, key: str) -> dict: ...
    def write_json(self, key: str, data: dict) -> None: ...
    def write_json_exclusive(self, key: str, data: dict) -> None: ...
    def compare_and_swap_json(self, key: str, expected: dict | None, value: dict) -> bool: ...
    def read_text(self, key: str) -> str: ...
    def write_text_atomic(self, key: str, value: str) -> None: ...
    def list(self, prefix: str = "") -> list[str]: ...
    def locked(self, key: str): ...


class LocalStorage:
    """Filesystem backend. Owns path validation, atomic writes and POSIX locks."""

    def __init__(self, base_dir: str = "~/.semantic_context_engine"):
        self.base_dir = str(Path(base_dir).expanduser().resolve())

    def _path(self, key: str) -> Path:
        if not isinstance(key, str) or not key or "\\" in key:
            raise ValueError("Storage keys must be non-empty relative POSIX paths")
        parts = key.split("/")
        if any(part in {"", ".", ".."} for part in parts) or key.startswith("/"):
            raise ValueError("Storage key escapes backend root")
        root = Path(self.base_dir)
        path = root.joinpath(*parts)
        resolved = path.resolve(strict=False)
        if not resolved.is_relative_to(root):
            raise ValueError("Storage key resolves outside backend root")
        return path

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def read_json(self, key: str) -> dict:
        path = self._path(key)
        if not path.exists():
            return {}
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError(f"Corrupt JSON mapping: {key}")
        return data

    def write_json(self, key: str, data: dict) -> None:
        self.write_text_atomic(key, json.dumps(data, indent=2, ensure_ascii=False))

    def write_json_exclusive(self, key: str, data: dict) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".snapshot-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def compare_and_swap_json(self, key: str, expected: dict | None, value: dict) -> bool:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.locked(key + ".lock"):
            current = self.read_json(key) if path.exists() else None
            if current != expected:
                return False
            self.write_json(key, value)
            return True

    def read_text(self, key: str) -> str:
        path = self._path(key)
        return path.read_text(encoding="utf-8")

    def write_text_atomic(self, key: str, value: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".write-", dir=path.parent, text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def list(self, prefix: str = "") -> list[str]:
        directory = self._path(prefix) if prefix else Path(self.base_dir)
        if not directory.exists():
            return []
        return sorted(
            path.relative_to(self.base_dir).as_posix()
            for path in directory.rglob("*")
            if path.is_file()
        )

    @contextmanager
    def locked(self, key: str) -> Iterator[None]:
        import fcntl

        # Backend coordination files are deliberately outside the namespace
        # key space so `list()` exposes only stored user artifacts.
        name = hashlib.sha256(self._key_for_lock(key).encode("utf-8")).hexdigest() + ".lock"
        path = Path(self.base_dir) / ".locks" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _key_for_lock(key: str) -> str:
        if (
            not isinstance(key, str)
            or not key
            or key.startswith("/")
            or "\\" in key
            or any(part in {"", ".", ".."} for part in key.split("/"))
        ):
            raise ValueError("Lock keys must be non-empty relative POSIX paths")
        return key


class MemoryStorage:
    """In-process conforming backend for tests and ephemeral applications."""

    def __init__(self):
        self._values: dict[str, str] = {}
        self._guard = RLock()
        self._locks: dict[str, RLock] = {}

    @staticmethod
    def _key(key: str) -> str:
        if not isinstance(key, str) or not key or key.startswith("/") or "\\" in key:
            raise ValueError("Storage keys must be non-empty relative POSIX paths")
        if any(part in {"", ".", ".."} for part in key.split("/")):
            raise ValueError("Storage key escapes backend root")
        return key

    def exists(self, key: str) -> bool:
        key = self._key(key)
        with self._guard:
            return key in self._values

    def read_json(self, key: str) -> dict:
        key = self._key(key)
        with self._guard:
            raw = self._values.get(key)
        if raw is None:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"Corrupt JSON mapping: {key}")
        return data

    def write_json(self, key: str, data: dict) -> None:
        key = self._key(key)
        with self._guard:
            self._values[key] = json.dumps(data, indent=2, ensure_ascii=False)

    def write_json_exclusive(self, key: str, data: dict) -> None:
        key = self._key(key)
        with self._guard:
            if key in self._values:
                raise FileExistsError(key)
            self._values[key] = json.dumps(data, indent=2, ensure_ascii=False)

    def compare_and_swap_json(self, key: str, expected: dict | None, value: dict) -> bool:
        key = self._key(key)
        with self._guard:
            current = json.loads(self._values[key]) if key in self._values else None
            if current != expected:
                return False
            self._values[key] = json.dumps(value, indent=2, ensure_ascii=False)
            return True

    def read_text(self, key: str) -> str:
        key = self._key(key)
        with self._guard:
            if key not in self._values:
                raise FileNotFoundError(key)
            return self._values[key]

    def write_text_atomic(self, key: str, value: str) -> None:
        key = self._key(key)
        with self._guard:
            self._values[key] = value

    def list(self, prefix: str = "") -> list[str]:
        prefix = self._key(prefix) if prefix else ""
        with self._guard:
            return sorted(
                k for k in self._values if not prefix or k == prefix or k.startswith(prefix + "/")
            )

    @contextmanager
    def locked(self, key: str):
        key = self._key(key)
        with self._guard:
            lock = self._locks.setdefault(key, RLock())
        with lock:
            yield


def storage_from_uri(uri: str) -> StorageProtocol:
    """Resolve supported local and memory URI forms; cloud schemes fail closed."""
    if not isinstance(uri, str) or not uri.strip():
        raise ValueError("Storage URI must be a non-empty string")
    uri = uri.strip()
    parsed = urlparse(uri)
    if parsed.scheme == "memory":
        if parsed.netloc not in {"", "default"}:
            raise ValueError("memory:// storage does not accept a host component")
        if parsed.path not in {"", "/"}:
            raise ValueError("memory:// storage is process-local and does not accept a path")
        return MemoryStorage()
    if parsed.scheme == "file":
        if parsed.netloc not in {"", "localhost"}:
            raise ValueError("file:// storage only supports local paths")
        return LocalStorage(unquote(parsed.path))
    if parsed.scheme and "://" in uri:
        raise ValueError(
            f"Unsupported storage scheme {parsed.scheme!r}; install a backend or use file:// or memory://"
        )
    return LocalStorage(uri)
