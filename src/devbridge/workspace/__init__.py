"""Filesystem checkpoints and organizational ownership, not OS access control."""

import hashlib
import os

from devbridge.config import Status, now, safe_path, within
from devbridge.contracts import digest
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager

IGNORED_DIRECTORIES = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".devbridge"}
MANAGED_ROOTS = {"tasks", "reports"}


def differences(before: dict[str, str], after: dict[str, str]) -> list[dict]:
    return [
        {
            "path": path,
            "kind": "added"
            if path not in before
            else "deleted"
            if path not in after
            else "modified",
            "before": before.get(path),
            "after": after.get(path),
        }
        for path in sorted(set(before) | set(after))
        if before.get(path) != after.get(path)
    ]


class WorkspaceManager:
    def __init__(self, project: ProjectManager):
        self.project, self.storage = project, project.storage

    def _cycles(self):
        from devbridge.cycles import IntegrationCycleManager

        return IntegrationCycleManager(self.project)

    def key(self, kind: str, task_id: str | None = None) -> str:
        return self._cycles().evidence_key(kind, task_id)

    @staticmethod
    def scope(task, cycle_id: str | None = None) -> str:
        scope = {"paths": task.allowed_paths, "assignee": task.assignee}
        if cycle_id:
            scope.update(
                cycle_id=cycle_id,
                task_id=task.id,
                direction=task.direction,
                contract_pins={k: v.model_dump(mode="json") for k, v in task.contract_pins.items()},
                required_contracts=task.required_contracts,
                required_checks=task.required_checks,
                completion_criteria=task.completion_criteria,
            )
        return digest(scope)

    def _preserve(self, keys: list[str]) -> None:
        from uuid import uuid4

        previous = {k: self.storage.read(k) for k in keys if self.storage.exists(k)}
        if previous:
            self.storage.write(f"{self.key('evidence-history')}/{uuid4().hex}.json", previous)

    def record(self, task, result: dict) -> None:
        cycle = self._cycles().current()
        key = self.key("receipts", task.id)
        self._preserve([key])
        self.storage.write(
            key,
            {
                **result,
                "valid": result["passed"],
                "member": task.assignee,
                "task_scope": self.scope(task, cycle.cycle_id if cycle else None),
                "checked_at": now(),
                **({"cycle_id": cycle.cycle_id} if cycle else {}),
            },
        )

    def tree(self) -> dict[str, str]:
        result = {}
        for directory, directories, files in os.walk(self.project.root, followlinks=False):
            base = (
                safe_path(self.project.root, os.path.relpath(directory, self.project.root))
                if directory != str(self.project.root)
                else self.project.root
            )
            for name in list(directories):
                path = base / name
                if name in IGNORED_DIRECTORIES or (
                    base == self.project.root and name in MANAGED_ROOTS
                ):
                    directories.remove(name)
                elif path.is_symlink() or path.is_junction():
                    raise DevBridgeError(f"Symlink/junction directories are unsupported: {path}")
            for name in sorted(files):
                if name == ".git":
                    continue  # A linked worktree has a .git file rather than a directory.
                path = base / name
                if base == self.project.root and name == "devbridge.contracts.lock.json":
                    continue  # Managed approval registry; independently checked by ContractManager.
                if path.suffix in {".pyc", ".pyo"}:
                    continue
                if path.is_symlink():
                    raise DevBridgeError(f"Symlink files are unsupported: {path}")
                with path.open("rb") as handle:
                    checksum = hashlib.file_digest(handle, "sha256").hexdigest()
                result[path.relative_to(self.project.root).as_posix()] = checksum
        return result

    def snapshot(self, task, replace: bool = False) -> dict:
        key = self.key("snapshots", task.id)
        with self.storage.transaction():
            cycles = self._cycles()
            cycles.task_guard(task, require_membership=True)
            if task.status not in {Status.ready, Status.in_progress, Status.blocked}:
                raise DevBridgeError("A checkpoint requires a ready, in_progress or blocked task")
            cycle = cycles.current()
            if self.storage.exists(key) and not replace:
                raise DevBridgeError(
                    "Checkpoint exists; --replace explicitly discards its previous evidence"
                )
            snapshot = {
                "task_id": task.id,
                "member": task.assignee,
                "created_at": now(),
                "files": self.tree(),
                **({"cycle_id": cycle.cycle_id} if cycle else {}),
            }
            self._preserve([key, self.key("receipts", task.id), self.key("reviews", task.id)])
            self.storage.write(key, snapshot)
            # Nullify old evidence without a non-atomic delete operation.
            self.storage.write(
                self.key("receipts", task.id),
                {"valid": False, **({"cycle_id": cycle.cycle_id} if cycle else {})},
            )
            self.storage.write(
                self.key("reviews", task.id),
                {
                    "approvals": [],
                    "sha256": None,
                    **({"cycle_id": cycle.cycle_id} if cycle else {}),
                },
            )
            return snapshot

    def changes(self, task) -> list[dict]:
        checkpoint = self.storage.read(self.key("snapshots", task.id))
        cycle = self._cycles().current()
        if cycle and checkpoint.get("cycle_id") != cycle.cycle_id:
            raise DevBridgeError("Snapshot belongs to a different cycle")
        if checkpoint["member"] != task.assignee:
            raise DevBridgeError("Checkpoint owner changed; replace checkpoint before work")
        return differences(checkpoint["files"], self.tree())

    def shared(self, changes: list[dict]) -> list[dict]:
        return [
            c
            for c in changes
            if any(within(c["path"], p) for p in self.project.config.shared_paths)
        ]

    def approve(self, task, member_id: str) -> dict:
        self.project.member(member_id)
        with self.storage.transaction():
            self._cycles().task_guard(task, require_membership=True)
            shared = self.shared(self.changes(task))
            if not shared:
                raise DevBridgeError("No shared resource changes to approve")
            checksum = digest(shared)
            key = self.key("reviews", task.id)
            review = self.storage.read(key)
            cycle = self._cycles().current()
            if cycle and review.get("cycle_id") != cycle.cycle_id:
                raise DevBridgeError("Approval belongs to a different cycle")
            approvals = review["approvals"] if review["sha256"] == checksum else []
            review = {
                "sha256": checksum,
                "approvals": sorted(set(approvals) | {member_id}),
                "reviewed_at": now(),
                **({"cycle_id": cycle.cycle_id} if cycle else {}),
            }
            self._preserve([key])
            self.storage.write(key, review)
            return review

    def inspect(self, task) -> dict:
        member = self.project.member(task.assignee) if task.assignee else None
        if not member:
            raise DevBridgeError("Claim the task first")
        changes = self.changes(task)
        conflicts = []
        for change in changes:
            path = change["path"]
            if not any(within(path, p) for p in task.allowed_paths):
                conflicts.append(f"{path}: outside task paths ({change['kind']})")
            elif not any(
                within(path, p) for p in member.allowed_paths + self.project.config.shared_paths
            ):
                conflicts.append(f"{path}: owned by another module ({change['kind']})")
        shared = self.shared(changes)
        if shared:
            review = self.storage.read(self.key("reviews", task.id))
            cycle = self._cycles().current()
            missing = {m.id for m in self.project.config.members} - set(review["approvals"])
            if (
                review["sha256"] != digest(shared)
                or missing
                or (cycle and review.get("cycle_id") != cycle.cycle_id)
            ):
                conflicts.append(
                    "Shared changes require fresh approvals from every member: "
                    + ", ".join(c["path"] for c in shared)
                )
        return {
            "task_id": task.id,
            "passed": not conflicts,
            "changes": changes,
            "conflicts": conflicts,
        }

    def check(self, task) -> dict:
        with self.storage.transaction():
            self._cycles().task_guard(task, require_membership=True)
            result = self.inspect(task)
            self.record(task, result)
            return result

    def integration_issues(self, tasks) -> list[str]:
        current = self.tree()
        cycles = self._cycles()
        cycle = cycles.current()
        baseline = cycles.baseline()
        issues, covered, writers = [], {}, {}
        by_id = {t.id: t for t in tasks}
        for key in self.storage.keys(self.key("receipts")):
            receipt = self.storage.read(key)
            if not receipt.get("valid"):
                issues.extend(receipt.get("conflicts", []))
                continue
            task = by_id.get(receipt["task_id"])
            if (
                not task
                or receipt.get("task_scope") != self.scope(task, cycle.cycle_id if cycle else None)
                or (cycle and receipt.get("cycle_id") != cycle.cycle_id)
            ):
                issues.append(f"Stale or orphan workspace receipt: {key}")
                continue
            for change in receipt["changes"]:
                path = change["path"]
                writers.setdefault(path, set()).add(task.id)
                if current.get(path) != change["after"]:
                    issues.append(f"{task.id}: file changed since validation: {path}")
                else:
                    covered[path] = change["after"]
                if not any(within(path, p) for p in task.allowed_paths):
                    issues.append(f"{task.id}: path no longer permitted: {path}")
            shared = self.shared(receipt["changes"])
            if shared:
                review = self.storage.read(self.key("reviews", task.id))
                if (
                    review["sha256"] != digest(shared)
                    or {m.id for m in self.project.config.members} - set(review["approvals"])
                    or (cycle and review.get("cycle_id") != cycle.cycle_id)
                ):
                    issues.append(f"{task.id}: shared approvals are stale or incomplete")
        for path, owners in writers.items():
            if len(owners) > 1:
                issues.append(f"Overlapping task results: {path} ({', '.join(sorted(owners))})")
        for change in differences(baseline, current):
            if change["path"] not in covered or covered[change["path"]] != change["after"]:
                issues.append(f"Unattributed/unvalidated {change['kind']}: {change['path']}")
        return sorted(set(issues))
