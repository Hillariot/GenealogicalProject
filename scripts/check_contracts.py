"""Offline CI comparison against a trusted PR base SHA; no fetch or network."""

import json
import os
from pathlib import Path

from devbridge.config import Contract
from devbridge.contracts import ContractManager, compatibility
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager
from devbridge.version_control import GitAdapter


def check(root: Path, base: str) -> list[str]:
    project = ProjectManager(root / "examples/genealogy-service")
    manager = ContractManager(project)
    issues = manager.verify()
    git = GitAdapter(root)
    previous = json.loads(
        git.read_file(base, "examples/genealogy-service/devbridge.contracts.lock.json")
    )
    current = manager.registry()
    members = {m.id for m in project.config.members}
    for name in previous.keys() | current.keys():
        old, new = previous.get(name), current.get(name)
        if not new:
            issues.append(f"Accepted contract removed: {name}")
        elif not old or old["sha256"] != new["sha256"]:
            if members - set(new.get("approvals", [])):
                issues.append(f"Missing checksum-specific participant declarations: {name}")
            if old:
                before, after = (
                    Contract.model_validate(old["contract"]),
                    Contract.model_validate(new["contract"]),
                )
                old_version, new_version = (
                    tuple(map(int, before.version.split("."))),
                    tuple(map(int, after.version.split("."))),
                )
                if new_version <= old_version or (
                    compatibility(before, after) and new_version[0] <= old_version[0]
                ):
                    issues.append(f"Incompatible/non-increasing contract version: {name}")
    return sorted(set(issues))


if __name__ == "__main__":
    try:
        base = os.environ.get("DEVBRIDGE_CI_BASE", "")
        if not base:
            raise DevBridgeError("Set DEVBRIDGE_CI_BASE to the trusted PR base commit SHA")
        issues = check(Path(__file__).resolve().parents[1], base)
        print(json.dumps({"passed": not issues, "issues": issues}))
        raise SystemExit(bool(issues))
    except (DevBridgeError, ValueError, OSError) as exc:
        print(str(exc))
        raise SystemExit(2) from None
