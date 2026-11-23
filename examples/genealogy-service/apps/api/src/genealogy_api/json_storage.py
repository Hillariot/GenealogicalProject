"""Separate immutable content-addressed JSON blobs. Never accesses original image keys."""

import hashlib
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from genealogy_api.service_errors import ServiceError


class JsonStorage:
    def __init__(self, root: Path, max_bytes=16777216):
        self.root = Path(root).absolute()
        self.max_bytes = max_bytes

    def encode(self, payload):
        data = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(data) > self.max_bytes:
            raise ServiceError(413, "Result exceeds JSON artifact limit")
        return data

    def path(self, key):
        if not re.fullmatch(r"json_[0-9a-f]{64}", key):
            raise ServiceError(503, "Result storage unavailable")
        if self.root.resolve() != self.root or self.root.is_symlink() or self.root.is_junction():
            raise ServiceError(503, "Result storage unavailable")
        p = self.root / key
        if p.is_symlink() or p.is_junction():
            raise ServiceError(503, "Result storage unavailable")
        return p

    def put(self, payload):
        data = self.encode(payload)
        sha = hashlib.sha256(data).hexdigest()
        key = "json_" + sha
        p = self.path(key)
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            if p.exists():
                if self.read_bytes(key) != data:
                    raise ServiceError(503, "Result integrity check failed")
                return key, len(data), sha
            with NamedTemporaryFile(
                "wb", dir=self.root, prefix=".json-", suffix=".tmp", delete=False
            ) as f:
                temporary = Path(f.name)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(temporary, p)
            except FileExistsError:
                if self.read_bytes(key) != data:
                    raise ServiceError(503, "Result integrity check failed") from None
            if os.name != "nt":
                fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return key, len(data), sha
        except OSError as exc:
            raise ServiceError(503, "Result storage unavailable") from exc
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def remove(self, key, size, sha256):
        path = self.path(key)
        if not self.root.is_dir():
            raise ServiceError(503, "Result storage unavailable")
        if not path.exists():
            return
        data = self.read_bytes(key)
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
            raise ServiceError(503, "Result integrity check failed")
        try:
            path.unlink()
            if os.name != "nt":
                fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except OSError as exc:
            raise ServiceError(503, "Result storage unavailable") from exc

    def read_bytes(self, key):
        try:
            p = self.path(key)
            if p.stat().st_size > self.max_bytes:
                raise ServiceError(503, "Result integrity check failed")
            data = p.read_bytes()
            if hashlib.sha256(data).hexdigest() != key.removeprefix("json_"):
                raise ServiceError(503, "Result integrity check failed")
            return data
        except OSError as exc:
            raise ServiceError(503, "Result storage unavailable") from exc
