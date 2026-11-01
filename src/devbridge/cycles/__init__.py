"""Sequential integration cycles, immutable archives and recoverable local commits."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any
from uuid import uuid4

from devbridge.config import CheckResult, Status, Task, now
from devbridge.contracts import ContractManager, digest
from devbridge.cycles.models import CycleCatalog, CycleReference, CycleStatus, IntegrationCycle
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager
from devbridge.storage.journal import OperationJournal, byte_hash, json_bytes

CURRENT = ".devbridge/cycles/current.json"
OPEN = {CycleStatus.active, CycleStatus.failed, CycleStatus.validating}


class IntegrationCycleManager:
    def __init__(self, project: ProjectManager):
        self.project = project
        self.storage = project.storage
        self.journal = OperationJournal(self.storage)

    @staticmethod
    def prefix(number: int) -> str:
        if number < 1:
            raise DevBridgeError("Cycle number must be positive")
        return f".devbridge/cycles/{number:04d}"

    def catalog(self) -> CycleCatalog | None:
        if not self.storage.exists(CURRENT):
            if self.storage.exists(".devbridge/cycle-format.json") or self.storage.files(
                ".devbridge/cycles"
            ):
                raise DevBridgeError(
                    "Cycle catalog missing; restore it from the operation journal/backup. Legacy fallback is disabled."
                )
            return None
        return CycleCatalog.model_validate(self.storage.read(CURRENT))

    def current(self) -> IntegrationCycle | None:
        catalog = self.catalog()
        return self.show(catalog.current_number) if catalog else None

    def show(self, number: int) -> IntegrationCycle:
        catalog = self.catalog()
        if not catalog or number > len(catalog.cycles) or number < 1:
            raise DevBridgeError(f"Unknown cycle: {number}")
        cycle = IntegrationCycle.model_validate(
            self.storage.read(f"{self.prefix(number)}/manifest.json")
        )
        if cycle.number != number or cycle.cycle_id != catalog.cycles[number - 1].cycle_id:
            raise DevBridgeError(f"Cycle identity mismatch: {number}")
        return cycle

    def history(self) -> list[IntegrationCycle]:
        catalog = self.catalog()
        return [self.show(ref.number) for ref in catalog.cycles] if catalog else []

    def require_writable(self) -> IntegrationCycle | None:
        self.journal.require_clear()
        cycle = self.current()
        if cycle:
            if cycle.status not in OPEN:
                raise DevBridgeError("Cycle is completed; start the next cycle before mutations")
            self.baseline()  # Full archive audits run at start/close/verify, not every save.
        return cycle

    def evidence_key(self, kind: str, task_id: str | None = None) -> str:
        cycle = self.current()
        prefix = self.prefix(cycle.number) if cycle else ".devbridge"
        return f"{prefix}/{kind}" + (f"/{task_id}.json" if task_id else "")

    def baseline(self) -> dict[str, str]:
        cycle = self.current()
        key = f"{self.prefix(cycle.number)}/baseline.json" if cycle else ".devbridge/baseline.json"
        baseline = self.storage.read(key)
        if cycle and digest(baseline) != cycle.baseline_hash:
            raise DevBridgeError(f"Cycle {cycle.number} baseline checksum mismatch")
        return baseline

    def archived_tasks(self) -> dict[str, dict]:
        result = {}
        catalog = self.catalog()
        for cycle in self.history():
            if cycle.status == CycleStatus.completed:
                prefix = self.prefix(cycle.number)
                seal = self.storage.read(f"{prefix}/seal.json")
                if digest(seal) != catalog.cycles[cycle.number - 1].seal_hash:
                    raise DevBridgeError(f"Cycle {cycle.number}: archive seal mismatch")
                for key in self.storage.keys(f"{self.prefix(cycle.number)}/tasks"):
                    if byte_hash(self.storage.read_bytes(key)) != seal["files"].get(
                        key[len(prefix) + 1 :]
                    ):
                        raise DevBridgeError(f"Archived task checksum mismatch: {key}")
                    task = self.storage.read(key)
                    result[task["id"]] = task
        return result

    def task_guard(self, task: Task, require_membership: bool = False) -> None:
        cycle = self.require_writable()
        if not cycle:
            return
        if task.id.casefold() in {key.casefold() for key in self.archived_tasks()}:
            raise DevBridgeError(
                f"Archived task {task.id} is immutable; use task follow-up OLD NEW"
            )
        if task.cycle_id and task.cycle_id != cycle.cycle_id:
            raise DevBridgeError(f"{task.id}: task belongs to a different cycle")
        if require_membership and task.id not in cycle.task_ids:
            raise DevBridgeError(f"{task.id}: use cycle add-task before activating the task")

    def operation_guard(self, scopes: Iterable[str], exclude: Iterable[str]) -> dict:
        from devbridge.workspace import WorkspaceManager

        excluded = set(exclude)
        evidence = {}
        for prefix in scopes:
            for key in self.storage.files(prefix):
                if key not in excluded:
                    evidence[key] = byte_hash(self.storage.read_bytes(key))
        from devbridge.version_control import GitAdapter

        git = GitAdapter.discover(self.project.root)
        return {
            **({"git": git.state()} if git else {}),
            "files": WorkspaceManager(self.project).tree(),
            "tasks": {
                k: byte_hash(self.storage.read_bytes(k))
                for k in self.storage.keys("tasks")
                if k not in excluded
            },
            "registry": byte_hash(self.storage.read_bytes("devbridge.contracts.lock.json")),
            "evidence": evidence,
            "scopes": list(scopes),
            "exclude": sorted(excluded),
        }

    def _commit(
        self,
        kind: str,
        writes: dict[str, bytes],
        scopes: list[str],
        expected_fingerprint: str | None = None,
    ) -> None:
        guard = self.operation_guard(scopes, writes)
        if issues := self.verify():
            raise DevBridgeError("; ".join(issues))
        if expected_fingerprint is not None:
            from devbridge.integration import IntegrationManager

            if IntegrationManager(self.project).fingerprint() != expected_fingerprint:
                raise DevBridgeError(
                    "Validated state changed during commit preparation; retry cycle close"
                )
        self.journal.execute(kind, writes, guard, lambda: self.operation_guard(scopes, writes))

    def recover(self) -> list[str]:
        with self.storage.transaction():
            recovered = []
            for key in self.journal.pending():
                record = self.storage.read(key)
                guard = record["guard"]
                self.journal.apply(
                    key, lambda g=guard: self.operation_guard(g["scopes"], g["exclude"])
                )
                recovered.append(record["operation_id"])
            if issues := self.verify():
                raise DevBridgeError("; ".join(issues))
            return recovered

    def verify(self, live_tasks: bool = True) -> list[str]:
        issues = []
        try:
            if self.journal.pending():
                return ["Interrupted cycle operation; run cycle recover"]
            self.journal.audit()
            catalog = self.catalog()
            if not catalog:
                return []
            previous_id, previous_seal = None, None
            for ref in catalog.cycles:
                cycle = self.show(ref.number)
                prefix = self.prefix(ref.number)
                baseline = self.storage.read(f"{prefix}/baseline.json")
                if digest(baseline) != cycle.baseline_hash:
                    issues.append(f"Cycle {ref.number}: baseline checksum mismatch")
                if (
                    cycle.previous_cycle_id != previous_id
                    or cycle.previous_seal_hash != previous_seal
                ):
                    issues.append(f"Cycle {ref.number}: broken history chain")
                if cycle.status == CycleStatus.completed:
                    seal = self.storage.read(f"{prefix}/seal.json")
                    if digest(seal) != ref.seal_hash:
                        issues.append(f"Cycle {ref.number}: archive seal mismatch")
                    actual = {
                        k[len(prefix) + 1 :]: byte_hash(self.storage.read_bytes(k))
                        for k in self.storage.files(prefix)
                        if k != f"{prefix}/seal.json"
                    }
                    if actual != seal.get("files"):
                        issues.append(f"Cycle {ref.number}: archive contents changed")
                    final = self.storage.read(f"{prefix}/final-state.json")
                    if digest(final) != cycle.final_state_hash:
                        issues.append(f"Cycle {ref.number}: final state checksum mismatch")
                    if cycle.git_revision and final.get("git_revision") != cycle.git_revision:
                        issues.append(f"Cycle {ref.number}: accepted Git revision mismatch")
                    if live_tasks:
                        for key in self.storage.keys(f"{prefix}/tasks"):
                            accepted = self.storage.read(key)
                            live_key = f"tasks/{accepted['id']}.json"
                            if (
                                not self.storage.exists(live_key)
                                or Task.model_validate(self.storage.read(live_key)).model_dump(
                                    mode="json"
                                )
                                != accepted
                            ):
                                issues.append(
                                    f"Archived task modified or missing: {accepted['id']}"
                                )
                elif ref.number != catalog.current_number or ref.seal_hash is not None:
                    issues.append(f"Cycle {ref.number}: incomplete cycle inside accepted history")
                previous_id, previous_seal = cycle.cycle_id, ref.seal_hash
            # Each subsequent baseline must exactly equal the preceding accepted tree.
            for ref in catalog.cycles[1:]:
                before = self.storage.read(f"{self.prefix(ref.number - 1)}/final-state.json")
                after = self.storage.read(f"{self.prefix(ref.number)}/baseline.json")
                if after != before["files"]:
                    issues.append(f"Cycle {ref.number}: baseline differs from previous final state")
                previous = self.show(ref.number - 1)
                current = self.show(ref.number)
                if previous.git_revision and current.baseline_git_revision != previous.git_revision:
                    issues.append(
                        f"Cycle {ref.number}: Git baseline differs from previous accepted revision"
                    )
        except (DevBridgeError, ValueError, OSError, KeyError, TypeError) as exc:
            issues.append(f"Cycle integrity error: {exc}")
        return sorted(set(issues))

    def _git_baseline(self, files: dict[str, str]) -> str | None:
        from devbridge.version_control import GitAdapter
        from devbridge.workspace import WorkspaceManager

        git = GitAdapter.discover(self.project.root)
        if git:
            state = git.state()
            if (
                state["clean"]
                and state["revision"]
                and WorkspaceManager(self.project).tree() == files
                and git.project_tree(state["revision"]) == files
            ):
                return state["revision"]
        return None

    def bind_git(self, revision: str) -> IntegrationCycle:
        from devbridge.version_control import GitAdapter

        with self.storage.transaction():
            cycle = self.require_writable()
            if not cycle:
                raise DevBridgeError("Start/migrate a cycle first")
            git = GitAdapter.discover(self.project.root)
            if not git:
                raise DevBridgeError("No Git repository at project root")
            sha = git.resolve(revision)
            if cycle.baseline_git_revision:
                if cycle.baseline_git_revision != sha:
                    raise DevBridgeError("Git baseline already pinned; it cannot be reset")
                return cycle
            if git.project_tree(sha) != self.baseline():
                raise DevBridgeError(
                    "Revision does not match the saved baseline; retained unchanged"
                )
            registry = json.loads(git.read_file(sha, "devbridge.contracts.lock.json"))
            if {
                name: {"version": value["version"], "sha256": value["sha256"]}
                for name, value in registry.items()
            } != {
                name: pin.model_dump(mode="json") for name, pin in cycle.contract_versions.items()
            }:
                raise DevBridgeError("Revision contracts differ from the saved baseline pins")
            cycle.baseline_git_revision = sha
            prefix = self.prefix(cycle.number)
            self._commit(
                "bind-git",
                {f"{prefix}/manifest.json": json_bytes(cycle.model_dump(mode="json"))},
                [prefix],
            )
            return cycle

    def migrate(
        self,
        name: str = "Imported development",
        description: str = "",
        task_ids: list[str] | None = None,
    ) -> IntegrationCycle:
        with self.storage.transaction():
            self.journal.require_clear()
            if cycle := self.current():
                if issues := self.verify():
                    raise DevBridgeError("; ".join(issues))
                return cycle  # Idempotent, including completed projects.
            return self._migrate(name, description, task_ids)

    def _migrate(self, name: str, description: str, task_ids: list[str] | None) -> IntegrationCycle:
        from devbridge.tasks import TaskManager
        from devbridge.workspace import WorkspaceManager

        if not self.storage.exists(".devbridge/baseline.json"):
            raise DevBridgeError(
                "Legacy baseline missing; restore .devbridge from backup or use workspace prepare only for a new backlog checkout"
            )
        tasks = TaskManager(self.project).list()
        selected = {t.id for t in tasks} if task_ids is None else set(task_ids)
        if selected - {t.id for t in tasks}:
            raise DevBridgeError("Unknown migration task")
        registry = ContractManager(self.project).registry()
        baseline = self.storage.read(".devbridge/baseline.json")
        if not isinstance(baseline, dict) or any(
            not isinstance(k, str)
            or not isinstance(v, str)
            or len(v) != 64
            or any(c not in "0123456789abcdef" for c in v)
            for k, v in baseline.items()
        ):
            raise DevBridgeError("Invalid legacy baseline; restore it, do not reset it")
        # Validate paths without demanding their present existence (deletions are legal).
        from devbridge.config import relative_path

        for path in baseline:
            relative_path(path)
        WorkspaceManager(self.project).tree()  # Reject unsafe links before writing migration data.
        cycle_id = f"cycle-0001-{uuid4().hex[:12]}"
        prefix = self.prefix(1)
        if self.storage.files(prefix):
            raise DevBridgeError(
                "Uncommitted cycle directory exists; inspect journal and use cycle recover"
            )
        stamp = now()
        cycle = IntegrationCycle(
            cycle_id=cycle_id,
            number=1,
            name=name,
            description=description,
            status=CycleStatus.active,
            created_at=stamp,
            started_at=stamp,
            baseline_id=f"baseline-{cycle_id}",
            baseline_hash=digest(baseline),
            task_ids=sorted(selected),
            contract_versions={
                n: {"version": v["version"], "sha256": v["sha256"]} for n, v in registry.items()
            },
            migrated_from="0.1.0",
            baseline_git_revision=self._git_baseline(baseline),
        )
        migration_id = uuid4().hex
        backup = f".devbridge/migrations/{migration_id}"
        originals = [
            ".devbridge/baseline.json",
            "devbridge.yaml",
            "devbridge.contracts.lock.json",
            *self.storage.keys("tasks"),
        ]
        scopes = [
            f".devbridge/{kind}"
            for kind in (
                "snapshots",
                "receipts",
                "reviews",
                "checks",
                "proposals",
                "evidence-history",
            )
        ]
        for scope in [*scopes, "reports"]:
            originals.extend(self.storage.files(scope))
        writes = {
            f"{backup}/backup/{key}": self.storage.read_bytes(key) for key in sorted(set(originals))
        }
        writes[f"{backup}/inventory.json"] = json_bytes(
            {k: byte_hash(self.storage.read_bytes(k)) for k in sorted(set(originals))}
        )
        writes[f"{prefix}/baseline.json"] = json_bytes(baseline)
        for kind in ("snapshots", "receipts", "reviews", "checks"):
            for key in self.storage.files(f".devbridge/{kind}"):
                data = self.storage.read(key)
                if not isinstance(data, dict):
                    raise DevBridgeError(f"Unsafe legacy record: {key}; original data retained")
                data = {**data, "cycle_id": cycle_id, "migrated_from": "0.1.0"}
                filename = key.split("/")[-1]
                task_id = filename.removesuffix(".json")
                if kind in {"snapshots", "receipts", "reviews"} and task_id not in selected:
                    raise DevBridgeError(
                        f"Legacy evidence for excluded task {task_id}; include it in the first cycle"
                    )
                if kind == "snapshots" and (
                    data.get("task_id") != task_id
                    or not isinstance(data.get("files"), dict)
                    or "member" not in data
                ):
                    raise DevBridgeError(
                        f"Malformed legacy snapshot: {key}; restore it before migration"
                    )
                if kind == "reviews" and (
                    not isinstance(data.get("approvals"), list) or "sha256" not in data
                ):
                    raise DevBridgeError(
                        f"Malformed legacy approvals: {key}; restore it before migration"
                    )
                if (
                    kind == "receipts"
                    and data.get("valid")
                    and (
                        data.get("task_id") != task_id or not isinstance(data.get("changes"), list)
                    )
                ):
                    raise DevBridgeError(
                        f"Malformed legacy receipt: {key}; restore it before migration"
                    )
                if kind == "receipts" and data.get("valid"):
                    task = next((t for t in tasks if t.id == task_id), None)
                    if not task or data.get("task_scope") != digest(
                        {"paths": task.allowed_paths, "assignee": task.assignee}
                    ):
                        raise DevBridgeError(
                            f"Stale legacy receipt: {task_id}; repair it before migration"
                        )
                    data["task_scope"] = WorkspaceManager.scope(task, cycle_id)
                # Existing confirmations remain bound to the original diff; cycle identity is
                # checked separately. Never create missing approvals or successful checks.
                if kind == "checks":
                    data["legacy_evidence"] = True
                writes[f"{prefix}/{kind}/{filename}"] = json_bytes(data)
        for key in self.storage.files(".devbridge/evidence-history"):
            writes[f"{prefix}/legacy-evidence-history/{key.split('/')[-1]}"] = (
                self.storage.read_bytes(key)
            )
        writes[f"{prefix}/manifest.json"] = json_bytes(cycle.model_dump(mode="json"))
        writes[".devbridge/cycle-format.json"] = json_bytes({"format_version": 2})
        catalog = CycleCatalog(
            current_number=1, cycles=[CycleReference(number=1, cycle_id=cycle_id)]
        )
        writes[CURRENT] = json_bytes(catalog.model_dump(mode="json"))  # Commit point, always last.
        self._commit("migrate", writes, scopes)
        return cycle

    def start(
        self, name: str | None = None, description: str = "", task_ids: list[str] | None = None
    ) -> IntegrationCycle:
        from devbridge.tasks import TaskManager
        from devbridge.workspace import WorkspaceManager

        with self.storage.transaction():
            self.journal.require_clear()
            previous = self.current()
            if previous is None:
                return self._migrate(name or "Development 1", description, task_ids)
            if issues := self.verify():
                raise DevBridgeError("; ".join(issues))
            if previous.status != CycleStatus.completed:
                raise DevBridgeError("Previous cycle is not completed")
            final = self.storage.read(f"{self.prefix(previous.number)}/final-state.json")
            if (
                previous.git_revision
                and self._git_baseline(final["files"]) != previous.git_revision
            ):
                raise DevBridgeError(
                    "Git HEAD must equal the previous accepted revision before starting the next cycle"
                )
            if (
                WorkspaceManager(self.project).tree() != final["files"]
                or self.storage.read("devbridge.contracts.lock.json") != final["contracts"]
            ):
                raise DevBridgeError(
                    "Working state differs from accepted final state; restore it before cycle start"
                )
            registry = ContractManager(self.project)
            if issues := registry.verify():
                raise DevBridgeError("; ".join(issues))
            selected = task_ids or []
            if len(selected) != len(set(selected)):
                raise DevBridgeError("Duplicate cycle task")
            number = previous.number + 1
            cycle_id = f"cycle-{number:04d}-{uuid4().hex[:12]}"
            prefix = self.prefix(number)
            if self.storage.files(prefix):
                raise DevBridgeError(
                    "Next cycle directory already exists; inspect recovery journal"
                )
            catalog = self.catalog()
            stamp = now()
            cycle = IntegrationCycle(
                cycle_id=cycle_id,
                number=number,
                name=name or f"Development {number}",
                description=description,
                status=CycleStatus.active,
                created_at=stamp,
                started_at=stamp,
                baseline_id=f"baseline-{cycle_id}",
                baseline_hash=digest(final["files"]),
                task_ids=selected,
                previous_cycle_id=previous.cycle_id,
                previous_seal_hash=catalog.cycles[-1].seal_hash,
                contract_versions=registry.pins(list(registry.registry())),
                baseline_git_revision=self._git_baseline(final["files"]),
            )
            writes = {f"{prefix}/baseline.json": json_bytes(final["files"])}
            for task_id in selected:
                task = TaskManager(self.project).get(task_id)
                if (
                    task.status != Status.backlog
                    or task.cycle_id
                    or task.id in self.archived_tasks()
                ):
                    raise DevBridgeError(
                        f"{task_id}: only unassigned backlog tasks can enter a new cycle"
                    )
                task.cycle_id = cycle_id
                task.updated_at = now()
                writes[f"tasks/{task.id}.json"] = json_bytes(task.model_dump(mode="json"))
            writes[f"{prefix}/manifest.json"] = json_bytes(cycle.model_dump(mode="json"))
            catalog.current_number = number
            catalog.cycles.append(CycleReference(number=number, cycle_id=cycle_id))
            writes[CURRENT] = json_bytes(catalog.model_dump(mode="json"))
            self._commit("start", writes, [self.prefix(c.number) for c in self.history()])
            return cycle

    def add_task(self, task_id: str) -> IntegrationCycle:
        from devbridge.tasks import TaskManager

        with self.storage.transaction():
            cycle = self.require_writable()
            if not cycle:
                raise DevBridgeError("Run cycle start first")
            task = TaskManager(self.project).get(task_id)
            if task_id in cycle.task_ids:
                return cycle
            self.task_guard(task)
            if task.status != Status.backlog or task.cycle_id:
                raise DevBridgeError("Only unassigned backlog tasks can be added")
            task.cycle_id = cycle.cycle_id
            task.updated_at = now()
            cycle.task_ids.append(task_id)
            writes = {
                f"tasks/{task_id}.json": json_bytes(task.model_dump(mode="json")),
                f"{self.prefix(cycle.number)}/manifest.json": json_bytes(
                    cycle.model_dump(mode="json")
                ),
            }
            self._commit("add-task", writes, [self.prefix(cycle.number)])
            return cycle

    def close(self, run_tests: bool = False) -> dict[str, Any]:
        from devbridge.integration import IntegrationManager
        from devbridge.tasks import TaskManager
        from devbridge.workspace import WorkspaceManager

        with self.storage.transaction():
            cycle = self.require_writable()
            if not cycle:
                raise DevBridgeError("No cycle; run cycle start or cycle migrate")
            if issues := self.verify():
                raise DevBridgeError("; ".join(issues))
            prefix = self.prefix(cycle.number)
            cycle.status = CycleStatus.validating
            self.storage.write(f"{prefix}/manifest.json", cycle.model_dump(mode="json"))
            try:
                report = IntegrationManager(self.project).report(run_tests)
            except Exception as exc:
                cycle.status = CycleStatus.failed
                cycle.errors = [str(exc)]
                self.storage.write(
                    f"{prefix}/attempts/{uuid4().hex}.json", {"error": str(exc), "at": now()}
                )
                self.storage.write(f"{prefix}/manifest.json", cycle.model_dump(mode="json"))
                raise
            cycle.integration_report = report
            cycle.test_results = [CheckResult.model_validate(r) for r in report["tests"]["results"]]
            if not report["integration_ready"]:
                cycle.status = CycleStatus.failed
                cycle.errors = [
                    *report["validation"]["issues"],
                    *[f"Pending task: {t}" for t in report["pending_tasks"]],
                ]
                if not report["tests"]["passed"]:
                    cycle.errors.append(report["tests"].get("reason", "Required tests failed"))
                self.storage.write(f"{prefix}/manifest.json", cycle.model_dump(mode="json"))
                return {
                    "completed": False,
                    "cycle": cycle.model_dump(mode="json"),
                    "report": report,
                }
            integration = IntegrationManager(self.project)
            if report["tests"].get("fingerprint") != integration.fingerprint():
                raise DevBridgeError(
                    "Working state changed since integration checks; retry cycle close"
                )
            selected = [TaskManager(self.project).get(t) for t in cycle.task_ids]
            from devbridge.version_control import GitAdapter

            git = GitAdapter.discover(self.project.root)
            cycle.git_revision = git.resolve() if git else None
            final = {
                "files": WorkspaceManager(self.project).tree(),
                "tasks": {t.id: t.model_dump(mode="json") for t in selected},
                "contracts": self.storage.read("devbridge.contracts.lock.json"),
                **({"git_revision": cycle.git_revision} if git else {}),
            }
            cycle.status = CycleStatus.completed
            cycle.completed_at = now()
            cycle.final_state_hash = digest(final)
            cycle.contract_versions = ContractManager(self.project).pins(list(final["contracts"]))
            cycle.errors = []
            report["cycle_status"] = "completed"
            cycle.integration_report = report
            writes = {
                f"{prefix}/final-state.json": json_bytes(final),
                f"{prefix}/integration-report.json": json_bytes(report),
                f"{prefix}/integration-report.md": self.storage.read_bytes(
                    f"{prefix}/reports/integration.md"
                ).replace(b"status: validating", b"status: completed"),
                f"{prefix}/contracts.json": json_bytes(final["contracts"]),
                f"{prefix}/project-config.json": json_bytes(
                    self.project.config.model_dump(mode="json")
                ),
            }
            for task in selected:
                writes[f"{prefix}/tasks/{task.id}.json"] = json_bytes(task.model_dump(mode="json"))
            writes[f"{prefix}/manifest.json"] = json_bytes(cycle.model_dump(mode="json"))
            # Hash every archive artifact, including all attempts, evidence and check runs.
            inventory = {
                k[len(prefix) + 1 :]: byte_hash(self.storage.read_bytes(k))
                for k in self.storage.files(prefix)
            }
            inventory.update({k[len(prefix) + 1 :]: byte_hash(v) for k, v in writes.items()})
            seal = {
                "cycle_id": cycle.cycle_id,
                "number": cycle.number,
                "previous_seal_hash": cycle.previous_seal_hash,
                "files": inventory,
            }
            writes[f"{prefix}/seal.json"] = json_bytes(seal)
            catalog = self.catalog()
            catalog.cycles[-1].seal_hash = digest(seal)
            writes[CURRENT] = json_bytes(catalog.model_dump(mode="json"))
            # Capture and recheck both tree and evidence immediately before publishing.
            if report["tests"]["fingerprint"] != integration.fingerprint():
                raise DevBridgeError(
                    "Working state changed before sealing; no completion committed"
                )
            self._commit(
                "close", writes, [prefix], expected_fingerprint=report["tests"]["fingerprint"]
            )
            return {"completed": True, "cycle": cycle.model_dump(mode="json"), "report": report}
