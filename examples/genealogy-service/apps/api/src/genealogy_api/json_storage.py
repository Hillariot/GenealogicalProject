"""Separate immutable content-addressed JSON blobs. Never accesses original image keys."""

import hashlib
import json
import logging
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from genealogy_api.service_errors import (
    ResultIntegrityError,
    ResultStorageUnavailable,
    ServiceError,
)

logger = logging.getLogger(__name__)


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
            raise ResultStorageUnavailable()
        if self.root.resolve() != self.root or self.root.is_symlink() or self.root.is_junction():
            raise ResultStorageUnavailable()
        p = self.root / key
        if p.is_symlink() or p.is_junction():
            raise ResultStorageUnavailable()
        return p

    def put(self, payload):
        data = self.encode(payload)
        sha = hashlib.sha256(data).hexdigest()
        key = "json_" + sha
        temporary = None
        try:
            p = self.path(key)
            self.root.mkdir(parents=True, exist_ok=True)
            if p.exists():
                if self.read_bytes(key) != data:
                    raise ResultIntegrityError()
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
                    raise ResultIntegrityError() from None
            if os.name != "nt":
                fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return key, len(data), sha
        except OSError as exc:
            raise ResultStorageUnavailable() from exc
        finally:
            if temporary:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not remove temporary result file")

    def remove(self, key, size, sha256):
        path = self.path(key)
        if not self.root.is_dir():
            raise ResultStorageUnavailable()
        if not path.exists():
            return
        data = self.read_bytes(key)
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
            raise ResultIntegrityError()
        try:
            path.unlink()
            if os.name != "nt":
                fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except OSError as exc:
            raise ResultStorageUnavailable() from exc

    def read_bytes(self, key):
        try:
            p = self.path(key)
            if p.stat().st_size > self.max_bytes:
                raise ResultIntegrityError()
            data = p.read_bytes()
            if hashlib.sha256(data).hexdigest() != key.removeprefix("json_"):
                raise ResultIntegrityError()
            return data
        except OSError as exc:
            raise ResultStorageUnavailable() from exc
