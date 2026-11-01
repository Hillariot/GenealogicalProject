"""Storage boundary: future implementations may target GitHub without changing managers."""

import json
import os
import tempfile
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

from devbridge.config import safe_path
from devbridge.errors import DevBridgeError


class StorageAdapter(ABC):
    def exists(self, key: str) -> bool:
        raise NotImplementedError

    def read_bytes(self, key: str) -> bytes:
        raise NotImplementedError

    def write_bytes(self, key: str, value: bytes) -> None:
        raise NotImplementedError

    def files(self, prefix: str) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def write_text(self, key: str, text: str) -> None: ...

    @abstractmethod
    def read(self, key: str) -> Any: ...

    @abstractmethod
    def write(self, key: str, value: Any) -> None: ...

    @abstractmethod
    def keys(self, prefix: str, suffix: str = ".json") -> list[str]: ...

    @abstractmethod
    def transaction(self): ...


class LocalStorage(StorageAdapter):
    def __init__(self, root: Path):
        self.root = root.resolve()

    def path(self, key: str) -> Path:
        return safe_path(self.root, key)

    def exists(self, key: str) -> bool:
        return self.path(key).exists()

    def read_bytes(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def files(self, prefix: str) -> list[str]:
        directory = self.path(prefix)
        if directory.is_symlink() or directory.is_junction():
            raise DevBridgeError(f"Symlink/junction in storage: {directory}")
        result = []
        for parent, directories, files in os.walk(directory, followlinks=False):
            for name in directories + files:
                path = Path(parent) / name
                if path.is_symlink() or path.is_junction():
                    raise DevBridgeError(f"Symlink/junction in storage: {path}")
            result.extend(
                (Path(parent) / name).relative_to(self.root).as_posix()
                for name in files
                if not (name.startswith(".") and name.endswith(".tmp"))
            )
        return sorted(result)

    def read(self, key: str) -> Any:
        path = self.path(key)
        try:
            text = path.read_text(encoding="utf-8-sig")
            return yaml.safe_load(text) if path.suffix in {".yml", ".yaml"} else json.loads(text)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise DevBridgeError(f"Cannot read {key}: {exc}") from exc

    def write_text(self, key: str, text: str) -> None:
        self.write_bytes(key, text.encode("utf-8"))

    def write_bytes(self, key: str, value: bytes) -> None:
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(value)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            if os.name != "nt":
                descriptor = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def write(self, key: str, value: Any) -> None:
        text = (
            yaml.safe_dump(value, allow_unicode=True, sort_keys=False)
            if Path(key).suffix in {".yaml", ".yml"}
            else json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        )
        self.write_text(key, text)

    def keys(self, prefix: str, suffix: str = ".json") -> list[str]:
        directory = self.path(prefix)
        return sorted(p.relative_to(self.root).as_posix() for p in directory.glob(f"*{suffix}"))

    @contextmanager
    def transaction(self):
        """Serialize local mutations. Never steal a potentially live process's lock."""
        lock = self.path(".devbridge/transaction.lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + 5
        while True:
            try:
                lock.mkdir()
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise DevBridgeError(
                        "Project is locked. If a process crashed, verify no DevBridge command "
                        "is running before removing .devbridge/transaction.lock."
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            lock.rmdir()
