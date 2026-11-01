"""Versioned, offline JSON Schema contracts with digest-bound unanimous approval."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker

from devbridge.config import Contract, ContractPin, now
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager

FORMATS = FormatChecker(formats=[])


@FORMATS.checks("date-time", raises=(ValueError, TypeError))
def date_time_format(value):
    if not isinstance(value, str):
        return True
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})", value
    ):
        return False
    return datetime.fromisoformat(value.upper().replace("Z", "+00:00")).tzinfo is not None


@FORMATS.checks("uri", raises=(ValueError, TypeError))
def uri_format(value):
    if not isinstance(value, str):
        return True
    if any(c.isspace() or ord(c) < 32 for c in value) or re.search(r"%(?![a-fA-F0-9]{2})", value):
        return False
    parsed = urlsplit(value)
    return bool(
        parsed.scheme and (parsed.netloc if parsed.scheme in {"http", "https"} else parsed.path)
    )


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def reject_external_refs(value: Any) -> None:
    # No lazy network retrieval, including via nested $id/resources.
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"$ref", "$dynamicRef"} and (
                not isinstance(child, str) or not child.startswith("#")
            ):
                raise DevBridgeError("Only local fragment JSON Schema references are supported")
            reject_external_refs(child)
    elif isinstance(value, list):
        for child in value:
            reject_external_refs(child)


def validate_contract(contract: Contract) -> None:
    _validate_cached(contract.model_dump_json())


@lru_cache(maxsize=256)
def _validate_cached(serialized: str) -> None:
    """Cache validation by full content, never by a path/mtime that might hide edits."""
    contract = Contract.model_validate_json(serialized)
    for side in ("input", "output"):
        schema = getattr(contract, f"{side}_schema")
        reject_external_refs(schema)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, format_checker=FORMATS)
        for index, example in enumerate(contract.examples[side]):
            errors = validation_errors(validator, example)
            if errors:
                raise DevBridgeError(f"{contract.name} {side} example {index}: {errors[0].message}")


def validation_errors(validator, payload):
    try:
        return list(validator.iter_errors(payload))
    except Exception as exc:
        # Reference evaluation errors (including dangling fragments and recursive schemas)
        # are invalid contract input, not an internal CLI traceback.
        raise DevBridgeError(f"Cannot evaluate JSON Schema: {exc}") from exc


def compatibility(previous: Contract, current: Contract) -> list[str]:
    """Conservative: a changed schema needs a major bump unless only annotations differ.

    This intentionally also flags changes that might be safe in a particular producer/consumer
    direction. General JSON Schema inclusion cannot be decided by this small local tool.
    """
    annotations = {"title", "description", "$comment", "examples", "default"}
    mappings = {"properties", "$defs", "definitions", "patternProperties", "dependentSchemas"}
    arrays = {"allOf", "anyOf", "oneOf", "prefixItems"}
    singles = {
        "not",
        "if",
        "then",
        "else",
        "items",
        "contains",
        "additionalProperties",
        "propertyNames",
        "unevaluatedItems",
        "unevaluatedProperties",
        "contentSchema",
    }

    def semantics(value):
        if isinstance(value, dict):
            result = {}
            for key, child in value.items():
                if key in annotations:
                    continue
                if key in mappings and isinstance(child, dict):
                    result[key] = {name: semantics(schema) for name, schema in child.items()}
                elif key in arrays and isinstance(child, list):
                    result[key] = [semantics(schema) for schema in child]
                elif key in singles:
                    result[key] = semantics(child)
                else:
                    result[key] = child  # Preserve literal enum/const data, including 'title'.
            return result
        return value

    changes = []
    for side in ("input", "output"):
        old = getattr(previous, f"{side}_schema")
        new = getattr(current, f"{side}_schema")
        if semantics(old) != semantics(new):
            added = set(new.get("required", [])) - set(old.get("required", []))
            detail = f"; new required fields: {', '.join(sorted(added))}" if added else ""
            changes.append(f"{side} schema changed; potentially incompatible{detail}")
    return changes


class ContractManager:
    def __init__(self, project: ProjectManager):
        self.project, self.storage = project, project.storage

    def list(self) -> list[Contract]:
        contracts = []
        for key in self.storage.keys("contracts"):
            contract = Contract.model_validate(self.storage.read(key))
            if key != f"contracts/{contract.name}.json":
                raise DevBridgeError(f"Contract filename/name mismatch: {key}")
            validate_contract(contract)
            contracts.append(contract)
        if not contracts:
            raise DevBridgeError("No contracts found")
        return contracts

    def get(self, name: str) -> Contract:
        for contract in self.list():
            if contract.name == name:
                return contract
        raise DevBridgeError(f"Unknown contract: {name}")

    def registry(self) -> dict:
        registry = self.storage.read("devbridge.contracts.lock.json")
        if not isinstance(registry, dict) or not registry:
            raise DevBridgeError("Missing or invalid contract registry")
        for name, accepted in registry.items():
            if not isinstance(accepted, dict):
                raise DevBridgeError(f"Invalid contract registry entry: {name}")
            pin = ContractPin.model_validate(
                {"version": accepted.get("version"), "sha256": accepted.get("sha256")}
            )
            contract = Contract.model_validate(accepted.get("contract"))
            if (
                contract.name != name
                or contract.version != pin.version
                or digest(contract.model_dump(mode="json")) != pin.sha256
            ):
                raise DevBridgeError(f"Corrupt accepted contract registry: {name}")
            validate_contract(contract)
        return registry

    def initialize(self) -> None:
        self.storage.write(
            "devbridge.contracts.lock.json",
            {
                c.name: {
                    "version": c.version,
                    "sha256": digest(c.model_dump(mode="json")),
                    "contract": c.model_dump(mode="json"),
                    "approvals": [],
                }
                for c in self.list()
            },
        )

    def verify(self) -> list[str]:
        registry = self.registry()
        contracts = {c.name: c for c in self.list()}
        errors = []
        for name in sorted(set(registry) | set(contracts)):
            if name not in registry:
                errors.append(f"Unapproved new contract: {name}")
            elif name not in contracts:
                errors.append(f"Contract was deleted: {name}")
            elif digest(contracts[name].model_dump(mode="json")) != registry[name]["sha256"]:
                errors.append(
                    f"Unapproved contract change: {name}; propose, approve, accept required"
                )
        return errors

    def pins(self, names: list[str]) -> dict[str, ContractPin]:
        issues = self.verify()
        if issues:
            raise DevBridgeError("; ".join(issues))
        registry = self.registry()
        for name in names:
            if name not in registry:
                raise DevBridgeError(f"Unknown contract: {name}")
        return {
            name: ContractPin(version=registry[name]["version"], sha256=registry[name]["sha256"])
            for name in names
        }

    def check_pins(self, task) -> list[str]:
        registry = self.registry()
        errors = []
        if set(task.contract_pins) != set(task.required_contracts):
            errors.append(f"{task.id}: missing/excess contract pins")
        for name in task.required_contracts:
            pin = task.contract_pins.get(name)
            accepted = registry.get(name)
            if pin and (
                not accepted
                or pin.version != accepted["version"]
                or pin.sha256 != accepted["sha256"]
            ):
                errors.append(f"{task.id}: stale contract {name}; task sync-contracts required")
        return errors

    def validate_payload(self, name: str, payload: Any, side: str = "output") -> None:
        if side not in {"input", "output"}:
            raise DevBridgeError("Contract side must be input or output")
        if issues := self.verify():
            raise DevBridgeError("; ".join(issues))
        schema = getattr(self.get(name), f"{side}_schema")
        errors = sorted(
            validation_errors(Draft202012Validator(schema, format_checker=FORMATS), payload),
            key=lambda e: str(list(e.path)),
        )
        if errors:
            raise DevBridgeError(f"{name}: {list(errors[0].path)}: {errors[0].message}")

    def propose(self, name: str) -> dict:
        with self.storage.transaction():
            self._cycle_guard()
            candidate = self.get(name)
            registry = self.registry()
            old = registry.get(name)
            payload = candidate.model_dump(mode="json")
            checksum = digest(payload)
            changes = []
            if old:
                if checksum == old["sha256"]:
                    raise DevBridgeError("Contract is unchanged")
                previous = Contract.model_validate(old["contract"])
                before = tuple(map(int, previous.version.split(".")))
                after = tuple(map(int, candidate.version.split(".")))
                if after <= before:
                    raise DevBridgeError("Changed contract requires a strictly higher version")
                changes = compatibility(previous, candidate)
                if changes and after[0] <= before[0]:
                    raise DevBridgeError(
                        "Potentially incompatible schema change requires a major version bump"
                    )
            proposal = {
                "name": name,
                "sha256": checksum,
                "previous_sha256": old["sha256"] if old else None,
                "version": candidate.version,
                "changes": changes,
                "approvals": [],
                "created_at": now(),
            }
            self.storage.write(f".devbridge/proposals/{name}.json", proposal)
            return proposal

    def _proposal(self, name: str) -> dict:
        candidate = self.get(name)
        proposal = self.storage.read(f".devbridge/proposals/{candidate.name}.json")
        if digest(candidate.model_dump(mode="json")) != proposal["sha256"]:
            raise DevBridgeError("Contract changed since proposal; propose again")
        previous = self.registry().get(name)
        if (previous["sha256"] if previous else None) != proposal["previous_sha256"]:
            raise DevBridgeError("Proposal baseline is stale; propose again")
        return proposal

    def approve(self, name: str, member_id: str) -> dict:
        self.project.member(member_id)
        with self.storage.transaction():
            self._cycle_guard()
            proposal = self._proposal(name)
            proposal["approvals"] = sorted(set(proposal["approvals"]) | {member_id})
            self.storage.write(f".devbridge/proposals/{name}.json", proposal)
            return proposal

    def accept(self, name: str) -> None:
        with self.storage.transaction():
            self._cycle_guard()
            proposal = self._proposal(name)
            required = {m.id for m in self.project.config.members}
            if missing := required - set(proposal["approvals"]):
                raise DevBridgeError(f"Missing approvals: {', '.join(sorted(missing))}")
            registry = self.registry()
            registry[name] = {
                "version": proposal["version"],
                "sha256": proposal["sha256"],
                "contract": self.get(name).model_dump(mode="json"),
                "approvals": proposal["approvals"],
                "accepted_at": now(),
            }
            self.storage.write("devbridge.contracts.lock.json", registry)

    def _cycle_guard(self) -> None:
        from devbridge.cycles import IntegrationCycleManager

        IntegrationCycleManager(self.project).require_writable()
