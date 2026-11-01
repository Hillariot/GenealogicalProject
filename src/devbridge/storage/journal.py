"""Durable, idempotent roll-forward journal; callers must hold the project lock."""

import base64
import hashlib
import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from devbridge.config import now, relative_path
from devbridge.contracts import digest
from devbridge.errors import DevBridgeError
from devbridge.storage import StorageAdapter


def byte_hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


class OperationJournal:
    def __init__(self, storage: StorageAdapter):
        self.storage = storage

    def pending(self) -> list[str]:
        pending = []
        for key in self.storage.keys(".devbridge/operations"):
            operation_id = key.split("/")[-1].removesuffix(".json")
            marker = f".devbridge/operations/commits/{operation_id}.json"
            if self.storage.exists(marker):
                commit = self.storage.read(marker)
                if (
                    commit.get("operation_id") != operation_id
                    or commit.get("status") != "committed"
                ):
                    raise DevBridgeError(f"Corrupt operation commit marker: {marker}")
                continue
            record = self.storage.read(key)
            checksum = record.pop("checksum", None)
            if checksum != digest(record):
                raise DevBridgeError(f"Corrupt operation journal: {key}")
            if record["status"] == "prepared":
                pending.append(key)
        return pending

    def audit(self) -> None:
        """Full payload audit at integration boundaries, separate from the hot lock gate."""
        for key in self.storage.keys(".devbridge/operations"):
            record = self.storage.read(key)
            checksum = record.pop("checksum", None)
            if checksum != digest(record):
                raise DevBridgeError(f"Corrupt operation journal: {key}")
            marker = f".devbridge/operations/commits/{record['operation_id']}.json"
            if self.storage.exists(marker):
                commit = self.storage.read(marker)
                if record["status"] != "committed" or commit.get("journal_checksum") != checksum:
                    raise DevBridgeError(f"Operation commit marker mismatch: {key}")

    def require_clear(self) -> None:
        if self.pending():
            raise DevBridgeError(
                "Interrupted operation; run devbridge cycle recover before mutations"
            )

    def execute(
        self, kind: str, writes: dict[str, bytes], guard: dict, current_guard: Callable[[], dict]
    ) -> str:
        self.require_clear()
        operation_id = uuid4().hex
        targets = {}
        for key, value in writes.items():
            relative_path(key)
            before = self.storage.read_bytes(key) if self.storage.exists(key) else None
            targets[key] = {
                "before": base64.b64encode(before).decode() if before is not None else None,
                "before_hash": byte_hash(before) if before is not None else None,
                "after": base64.b64encode(value).decode(),
                "after_hash": byte_hash(value),
            }
        record = {
            "operation_id": operation_id,
            "kind": kind,
            "status": "prepared",
            "created_at": now(),
            "guard": guard,
            "writes": targets,
        }
        key = f".devbridge/operations/{operation_id}.json"
        self._save(key, record)
        self.apply(key, current_guard)
        return operation_id

    def _save(self, key: str, record: dict) -> None:
        self.storage.write(key, {**record, "checksum": digest(record)})

    def apply(self, key: str, current_guard: Callable[[], dict]) -> None:
        record = self.storage.read(key)
        checksum = record.pop("checksum", None)
        if digest(record) != checksum:
            raise DevBridgeError(f"Corrupt operation journal: {key}")
        if record["status"] == "committed":
            return
        if current_guard() != record["guard"]:
            raise DevBridgeError(
                "Working state changed after journal preparation; restore expected files/tasks/contracts and retry cycle recover. No history was reset."
            )
        # Preflight all targets before writing any: never overwrite an unrelated edit.
        for target, values in record["writes"].items():
            if target == ".devbridge/cycles/current.json" and current_guard() != record["guard"]:
                raise DevBridgeError(
                    "Working state changed before commit; run cycle recover after restoring expected state"
                )
            existing = (
                byte_hash(self.storage.read_bytes(target)) if self.storage.exists(target) else None
            )
            if existing not in {values["before_hash"], values["after_hash"]}:
                raise DevBridgeError(f"Recovery target modified externally: {target}")
            if byte_hash(base64.b64decode(values["after"])) != values["after_hash"]:
                raise DevBridgeError(f"Corrupt journal payload: {target}")
        for target, values in record["writes"].items():
            value = base64.b64decode(values["after"])
            if target == ".devbridge/cycles/current.json" and current_guard() != record["guard"]:
                raise DevBridgeError(
                    "Working state changed before publication; restore expected state and use cycle recover"
                )
            if (
                not self.storage.exists(target)
                or byte_hash(self.storage.read_bytes(target)) != values["after_hash"]
            ):
                self.storage.write_bytes(target, value)
        record["status"] = "committed"
        record["committed_at"] = now()
        self._save(key, record)
        # Publish this small performance index only AFTER the authoritative commit.
        try:
            self.storage.write(
                f".devbridge/operations/commits/{record['operation_id']}.json",
                {
                    "operation_id": record["operation_id"],
                    "status": "committed",
                    "journal_checksum": digest(record),
                },
            )
        except OSError:
            pass  # A missing index only makes the next scan slower; recovery remains safe.
