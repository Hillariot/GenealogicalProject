"""Small standalone validation and atomic JSON I/O boundary, independent of DevBridge."""

import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import NamedTemporaryFile
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


def relative_path(value: str) -> str:
    value = value.replace(chr(92), "/").rstrip("/")
    if (
        not value
        or PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).drive
        or any(p in {"", ".", ".."} for p in value.split("/"))
        or any(c in value for c in ':*?"<>|' + chr(0) + chr(10) + chr(13))
    ):
        raise ValueError("Unsafe relative path")
    return value


def safe_path(root: Path, value: str) -> Path:
    root = root.absolute()
    candidate = root / relative_path(value)
    if root.resolve() != root or not candidate.resolve().is_relative_to(root):
        raise ValueError("Path escapes storage root or uses a linked root")
    current = candidate
    while current != root:
        if current.is_symlink() or current.is_junction():
            raise ValueError("Linked storage paths are not supported")
        current = current.parent
    return candidate


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root.absolute()

    def path(self, key: str) -> Path:
        return safe_path(self.root, key)

    def read(self, key: str):
        return json.loads(self.path(key).read_text(encoding="utf-8-sig"))

    def write_bytes(self, key: str, value: bytes):
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                "wb", dir=path.parent, prefix=".ocr-", suffix=".tmp", delete=False
            ) as f:
                temporary = Path(f.name)
                f.write(value)
                f.flush()
                os.fsync(f.fileno())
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

    def write(self, key: str, value):
        self.write_bytes(
            key, (json.dumps(value, ensure_ascii=False, indent=2) + chr(10)).encode("utf-8")
        )
