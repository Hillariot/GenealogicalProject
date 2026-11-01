"""Revalidate committed task results locally after human-controlled Git integration."""

import json

from devbridge.config import Status
from devbridge.contracts import ContractManager
from devbridge.cycles import IntegrationCycleManager
from devbridge.errors import DevBridgeError
from devbridge.storage.journal import json_bytes
from devbridge.tasks import TaskManager
from devbridge.version_control import GitAdapter
from devbridge.workspace import WorkspaceManager, differences


class GitIntegrationManager:
    def __init__(self, project):
        self.project, self.storage = project, project.storage
        self.git = GitAdapter.discover(project.root)
        if not self.git:
            raise DevBridgeError("No Git repository at project root")

    def _key(self, task_id: str) -> str:
        return IntegrationCycleManager(self.project).evidence_key("git-reviews", task_id)

    def prepare_workspace(self, task_id: str, base: str) -> dict:
        """Fresh task checkout, including later cycles with historical done tasks."""
        with self.storage.transaction():
            cycles = IntegrationCycleManager(self.project)
            cycles.journal.require_clear()
            if self.storage.files(".devbridge"):
                raise DevBridgeError(
                    "Local state already exists; restore/recover it instead of resetting a baseline"
                )
            task = TaskManager(self.project).get(task_id)
            TaskManager(self.project).validate(task)
            if task.status != Status.backlog:
                raise DevBridgeError("Fresh Git task checkout requires a backlog task")
            sha = self.git.resolve(base)
            if self.git.resolve() != sha or self.git.changed_files():
                raise DevBridgeError("Checkout must be clean and exactly at the selected base SHA")
            files = WorkspaceManager(self.project).tree()
            if self.git.project_tree(sha) != files:
                raise DevBridgeError("Observed files differ from the selected Git commit")
            if issues := ContractManager(self.project).verify():
                raise DevBridgeError("; ".join(issues))
            checkout = {
                "base_revision": sha,
                "task_id": task.id,
                "historical_receipts_imported": False,
            }
            cycles._commit(
                "git-prepare",
                {
                    ".devbridge/git-checkout.json": json_bytes(checkout),
                    ".devbridge/baseline.json": json_bytes(files),
                },
                [],
            )
            return checkout

    def readiness(self, task_id: str, base: str, head: str | None = None) -> dict:
        task = TaskManager(self.project).get(task_id)
        TaskManager(self.project).validate(task)
        key = self._key(task.id)
        approvals = self.storage.read(key) if self.storage.exists(key) else None
        return self.git.readiness(self.project, task, base, approvals, head=head)

    def approve(self, task_id: str, member_id: str, base: str, head: str | None = None) -> dict:
        self.project.member(member_id)
        with self.storage.transaction():
            IntegrationCycleManager(self.project).require_writable()
            result = self.readiness(task_id, base, head)
            if not result["shared_changes"]:
                raise DevBridgeError("No shared changes to approve")
            key = self._key(task_id)
            previous = self.storage.read(key) if self.storage.exists(key) else {}
            approvals = (
                previous.get("approvals", [])
                if previous.get("sha256") == result["shared_checksum"]
                else []
            )
            review = {
                "sha256": result["shared_checksum"],
                "approvals": sorted(set(approvals) | {member_id}),
                "github_review_verified": False,
            }
            self.storage.write(key, review)
            return review

    def record_task(self, task_id: str, revision: str, base: str | None = None) -> dict:
        with self.storage.transaction():
            cycles = IntegrationCycleManager(self.project)
            cycle = cycles.require_writable()
            if not cycle or not cycle.baseline_git_revision:
                raise DevBridgeError("A cycle with a pinned Git baseline is required")
            task = TaskManager(self.project).get(task_id)
            cycles.task_guard(task, require_membership=True)
            if task.status != Status.done:
                raise DevBridgeError(
                    "Committed task must be done before recording integration evidence"
                )
            sha = self.git.resolve(revision)
            task_base = self.git.resolve(base or cycle.baseline_git_revision)
            if (
                self.git._run(
                    "merge-base",
                    "--is-ancestor",
                    cycle.baseline_git_revision,
                    task_base,
                    allowed=(0, 1),
                ).returncode
                or self.git._run(
                    "merge-base", "--is-ancestor", task_base, sha, allowed=(0, 1)
                ).returncode
            ):
                raise DevBridgeError(
                    "Task base must descend from the cycle baseline and precede the task revision"
                )
            if self.git.project_tree(task_base) != cycles.baseline() or self.git.read_file(
                task_base, "devbridge.contracts.lock.json"
            ) != self.git.read_file(cycle.baseline_git_revision, "devbridge.contracts.lock.json"):
                raise DevBridgeError(
                    "Task base may only add lifecycle metadata to the saved cycle baseline"
                )
            if self.git._run(
                "merge-base", "--is-ancestor", sha, self.git.resolve(), allowed=(0, 1)
            ).returncode:
                raise DevBridgeError("Task revision is not integrated into HEAD")
            if json.loads(self.git.read_file(sha, f"tasks/{task.id}.json")) != task.model_dump(
                mode="json"
            ):
                raise DevBridgeError("Current task metadata differs from the task revision")
            result = self.readiness(task_id, task_base, sha)
            if not result["passed"]:
                raise DevBridgeError("; ".join(result["issues"]))
            before, after = (
                self.git.project_tree(cycle.baseline_git_revision),
                self.git.project_tree(sha),
            )
            changes = differences(before, after)
            workspace = WorkspaceManager(self.project)
            current = workspace.tree()
            if any(current.get(c["path"]) != c["after"] for c in changes):
                raise DevBridgeError("Task output changed after its accepted revision")
            receipt = {
                "task_id": task.id,
                "passed": True,
                "changes": changes,
                "conflicts": [],
                "git_revision": sha,
                "git_base_revision": cycle.baseline_git_revision,
                "git_task_base_revision": task_base,
                "github_review_verified": False,
            }
            # Preserve the old workspace gate's exact shared-diff approvals as well.
            shared = workspace.shared(changes)
            if shared:
                from devbridge.contracts import digest

                self.storage.write(
                    workspace.key("reviews", task.id),
                    {
                        "sha256": digest(shared),
                        "approvals": self.storage.read(self._key(task.id))["approvals"],
                        "cycle_id": cycle.cycle_id,
                    },
                )
            workspace.record(task, receipt)
            return receipt
