"""Task lifecycle, dependency gates, pinned contracts and review evidence."""

from __future__ import annotations

from devbridge.config import CheckResult, Status, Task, check_cycles, now, within
from devbridge.contracts import ContractManager
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager
from devbridge.workspace import WorkspaceManager

TRANSITIONS = {
    Status.backlog: {Status.ready, Status.blocked},
    Status.ready: {Status.backlog, Status.in_progress, Status.blocked},
    Status.in_progress: {Status.review, Status.blocked},
    Status.blocked: {Status.backlog, Status.ready, Status.in_progress},
    Status.review: {Status.in_progress, Status.done, Status.blocked},
    Status.done: {Status.ready, Status.blocked},
}
GATED = {Status.ready, Status.in_progress, Status.review, Status.done}


class TaskManager:
    def __init__(self, project: ProjectManager):
        self.project, self.storage = project, project.storage

    def list(self) -> list[Task]:
        tasks = []
        for key in self.storage.keys("tasks"):
            task = Task.model_validate(self.storage.read(key))
            if key != f"tasks/{task.id}.json":
                raise DevBridgeError(f"Task filename/ID mismatch: {key}")
            tasks.append(task)
        check_cycles({t.id: t.dependencies for t in tasks})
        return tasks

    def get(self, task_id: str) -> Task:
        for task in self.list():
            if task.id == task_id:
                return task
        raise DevBridgeError(f"Unknown task: {task_id}")

    def validate(self, task: Task) -> None:
        from devbridge.cycles import IntegrationCycleManager

        cycle = IntegrationCycleManager(self.project).current()
        if cycle and task.id in cycle.task_ids and task.cycle_id != cycle.cycle_id:
            if not (cycle.migrated_from == "0.1.0" and task.cycle_id is None):
                raise DevBridgeError(f"{task.id}: task/cycle identity mismatch")
        eligible = [m for m in self.project.config.members if m.direction == task.direction]
        if task.assignee:
            eligible = [self.project.member(task.assignee)]
        if not eligible or any(m.direction != task.direction for m in eligible):
            raise DevBridgeError(f"{task.id}: assignee/direction mismatch")
        if not any(
            all(
                any(within(p, a) for a in m.allowed_paths + self.project.config.shared_paths)
                for p in task.allowed_paths
            )
            for m in eligible
        ):
            raise DevBridgeError(f"{task.id}: task paths exceed member's permitted area")
        if any(c not in self.project.config.checks for c in task.required_checks):
            raise DevBridgeError(f"{task.id}: unknown trusted check")

    def dependency_issues(self, task: Task) -> list[str]:
        from devbridge.cycles import IntegrationCycleManager

        cycles = IntegrationCycleManager(self.project)
        accepted = cycles.archived_tasks()
        by_id = {t.id: t for t in self.list()}
        return [
            f"{task.id}: dependency {d} is not done"
            for d in task.dependencies
            if (
                accepted[d]["status"] != "done"
                if d in accepted
                else d not in by_id or by_id[d].status != Status.done
            )
        ]

    def save(self, task: Task) -> None:
        self._guard(task)
        task.updated_at = now()
        self.storage.write(f"tasks/{task.id}.json", task.model_dump(mode="json"))

    def create(self, task: Task) -> Task:
        with self.storage.transaction():
            self._guard(task)
            if task.cycle_id:
                raise DevBridgeError("Create an unassigned backlog task, then use cycle add-task")
            tasks = self.list()
            if task.id.casefold() in {t.id.casefold() for t in tasks}:
                raise DevBridgeError(f"Task already exists: {task.id}")
            self.validate(task)
            check_cycles({t.id: t.dependencies for t in [*tasks, task]})
            task.contract_pins = ContractManager(self.project).pins(task.required_contracts)
            task.check_results = []
            if task.status != Status.backlog:
                raise DevBridgeError("New tasks must start in backlog")
            self.save(task)
            return task

    def _guard(self, task: Task, membership: bool = False) -> None:
        from devbridge.cycles import IntegrationCycleManager

        IntegrationCycleManager(self.project).task_guard(task, membership)

    def follow_up(self, original_id: str, new_id: str) -> Task:
        from devbridge.cycles import IntegrationCycleManager

        source = IntegrationCycleManager(self.project).archived_tasks().get(original_id)
        if not source:
            raise DevBridgeError("Follow-up requires an archived task in a completed cycle")
        task = Task.model_validate(source).model_copy(deep=True)
        task.id, task.status, task.cycle_id = new_id, Status.backlog, None
        task.origin_task_id = original_id
        task.dependencies = [original_id]
        task.check_results, task.contract_pins = [], {}
        # Revalidate the new identifier rather than trusting model_copy updates.
        return self.create(Task.model_validate(task.model_dump(mode="json")))

    def claim(self, task_id: str, member_id: str) -> Task:
        with self.storage.transaction():
            task = self.get(task_id)
            self._guard(task)
            if task.assignee and task.assignee != member_id:
                raise DevBridgeError(f"Task already assigned to {task.assignee}")
            task.assignee = self.project.member(member_id).id
            self.validate(task)
            self.save(task)
            return task

    def sync_contracts(self, task_id: str) -> Task:
        with self.storage.transaction():
            task = self.get(task_id)
            self._guard(task)
            if task.status not in {Status.backlog, Status.ready, Status.blocked}:
                raise DevBridgeError(
                    "Move task to blocked/ready before changing its contract baseline"
                )
            task.contract_pins = ContractManager(self.project).pins(task.required_contracts)
            task.check_results = []
            self.save(task)
            return task

    def update(self, task_id: str, status: Status) -> Task:
        # One lock covers the complete state transition, including validation evidence.
        with self.storage.transaction():
            task = self.get(task_id)
            self._guard(task, membership=True)
            if status not in TRANSITIONS[task.status]:
                raise DevBridgeError(f"Invalid status transition: {task.status} -> {status}")
            self.validate(task)
            if status in GATED:
                if not task.assignee:
                    raise DevBridgeError("Claim the task before activating it")
                issues = self.dependency_issues(task)
                contracts = ContractManager(self.project)
                issues += contracts.verify() + contracts.check_pins(task)
                if issues:
                    raise DevBridgeError("; ".join(issues))
            if status in {Status.review, Status.done}:
                workspace = WorkspaceManager(self.project)
                result = workspace.inspect(task)
                if not result["passed"]:
                    raise DevBridgeError("; ".join(result["conflicts"]))
                if task.required_checks:
                    from devbridge.integration import IntegrationManager

                    check_results = IntegrationManager(self.project).run_checks(
                        task.required_checks
                    )
                    task.check_results = [
                        CheckResult.model_validate(r) for r in check_results["results"]
                    ]
                    if not check_results["passed"]:
                        self.save(task)
                        raise DevBridgeError(
                            "Required checks failed; task status unchanged, see task check_results"
                        )
                # Detect tracked file writes by a supposedly read-only test command.
                final = workspace.inspect(task)
                if final != result:
                    raise DevBridgeError(
                        "Check commands changed project files; inspect and rerun validation"
                    )
                workspace.record(task, result)
            if status in {Status.ready, Status.in_progress}:
                task.check_results = []
            task.status = status
            self.save(task)
            return task
