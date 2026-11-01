"""Integration gates and explicitly trusted, shell-free local checks."""

import os
import signal
import subprocess
import sys
from uuid import uuid4

from devbridge.config import CheckResult, Status, now, safe_path
from devbridge.contracts import ContractManager, digest
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager
from devbridge.storage.journal import byte_hash
from devbridge.tasks import TaskManager
from devbridge.version_control import GitAdapter
from devbridge.workspace import WorkspaceManager


class IntegrationManager:
    def __init__(self, project: ProjectManager):
        self.project, self.storage = project, project.storage

    def _cycles(self):
        from devbridge.cycles import IntegrationCycleManager

        return IntegrationCycleManager(self.project)

    def validate(self) -> dict:
        cycles = self._cycles()
        cycle = cycles.current()
        issues = cycles.verify()
        config = self.project.config
        for path in config.required_files + config.documentation:
            if not safe_path(self.project.root, path).is_file():
                issues.append(f"Missing required file: {path}")
        for module in config.modules:
            if not safe_path(self.project.root, module.path).is_dir():
                issues.append(f"Missing module directory: {module.path}")
        contracts = ContractManager(self.project)
        issues += contracts.verify()
        tasks = TaskManager(self.project)
        all_tasks = tasks.list()
        if cycle:
            by_id = {t.id: t for t in all_tasks}
            issues += [f"Missing cycle task: {t}" for t in cycle.task_ids if t not in by_id]
            all_tasks = [by_id[t] for t in cycle.task_ids if t in by_id]
        workspace = WorkspaceManager(self.project)
        for task in all_tasks:
            try:
                tasks.validate(task)
            except DevBridgeError as exc:
                issues.append(str(exc))
            issues += contracts.check_pins(task)
            if task.status in {Status.ready, Status.in_progress, Status.review, Status.done}:
                issues += tasks.dependency_issues(task)
            if task.status == Status.done:
                key = workspace.key("receipts", task.id)
                if not self.storage.exists(key) or not self.storage.read(key).get("valid"):
                    issues.append(f"{task.id}: done without validated workspace evidence")
        try:
            issues += workspace.integration_issues(all_tasks)
        except DevBridgeError as exc:
            issues.append(str(exc))
        git = GitAdapter.discover(self.project.root)
        if git:
            state = git.state()
            if not state["clean"] or not state["revision"]:
                issues.append("Git integration requires a clean, committed working tree")
            if state["revision"] and git.project_tree(state["revision"]) != workspace.tree():
                issues.append(
                    "Observed project files differ from Git HEAD; ignored/uncommitted outputs cannot be accepted as a commit"
                )
            if cycle:
                if not cycle.baseline_git_revision:
                    issues.append(
                        "Cycle has no Git baseline; bind the exact saved baseline with cycle bind-git"
                    )
                else:
                    try:
                        issues += git.contract_issues(self.project, cycle.baseline_git_revision)
                        ancestor = git._run(
                            "merge-base",
                            "--is-ancestor",
                            git.resolve(cycle.baseline_git_revision),
                            git.resolve(),
                            allowed=(0, 1),
                        )
                        if ancestor.returncode:
                            issues.append("Git HEAD does not descend from the cycle baseline")
                    except DevBridgeError as exc:
                        issues.append(str(exc))
        return {"passed": not issues, "issues": sorted(set(issues)), "checked_at": now()}

    def fingerprint(self) -> str:
        cycles = self._cycles()
        cycle = cycles.current()
        evidence = {}
        if cycle:
            prefix = cycles.prefix(cycle.number)
            evidence[f"{prefix}/baseline.json"] = byte_hash(
                self.storage.read_bytes(f"{prefix}/baseline.json")
            )
            for kind in ("snapshots", "receipts", "reviews"):
                evidence.update(
                    {
                        key: byte_hash(self.storage.read_bytes(key))
                        for key in self.storage.files(f"{prefix}/{kind}")
                    }
                )
        git = GitAdapter.discover(self.project.root)
        return digest(
            {
                **({"git": git.state()} if git else {}),
                "files": WorkspaceManager(self.project).tree(),
                "tasks": {
                    key: self.storage.read(key)
                    for key in self.storage.keys("tasks")
                    if not cycle
                    or key.removeprefix("tasks/").removesuffix(".json") in cycle.task_ids
                },
                "accepted_contracts": self.storage.read("devbridge.contracts.lock.json"),
                **(
                    {
                        "cycle_id": cycle.cycle_id,
                        "task_ids": cycle.task_ids,
                        "workspace_evidence": evidence,
                    }
                    if cycle
                    else {}
                ),
            }
        )

    def run_checks(self, names: list[str] | None = None) -> dict:
        cycle = self._cycles().require_writable()
        names = list(self.project.config.checks) if names is None else names
        if len(names) != len(set(names)):
            raise DevBridgeError("Duplicate check name")
        for name in names:
            if name not in self.project.config.checks:
                raise DevBridgeError(f"Check is not in trusted configuration: {name}")
        before = self.fingerprint()
        results = []
        for name in names:
            command = self.project.config.checks[name]
            argv = [sys.executable if arg == "{python}" else arg for arg in command.argv]
            details = ""
            passed = False
            try:
                # Spool output to disk, rather than holding unbounded test output in memory.
                import tempfile

                with tempfile.TemporaryFile() as output:
                    process = subprocess.Popen(
                        argv,
                        cwd=self.project.root,
                        shell=False,
                        stdin=subprocess.DEVNULL,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        start_new_session=os.name != "nt",
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                    )
                    try:
                        returncode = process.wait(timeout=command.timeout_seconds)
                        passed = returncode == 0
                        details = f"exit code {returncode}\n"
                    except subprocess.TimeoutExpired:
                        try:
                            if os.name == "nt":
                                subprocess.run(
                                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                    capture_output=True,
                                    check=False,
                                    timeout=10,
                                )
                            else:
                                os.killpg(process.pid, signal.SIGKILL)
                        finally:
                            if process.poll() is None:
                                process.kill()
                            process.wait()
                        details = f"Timeout after {command.timeout_seconds}s\n"
                    output.seek(0)
                    details += output.read(32000).decode("utf-8", errors="replace")
                    if output.read(1):
                        details += "\n[output truncated]"
            except (OSError, subprocess.SubprocessError) as exc:
                details = str(exc)
            results.append(
                CheckResult(name=name, passed=passed, details=details).model_dump(mode="json")
            )
        after = self.fingerprint()
        if after != before:
            results.append(
                CheckResult(
                    name="read-only-checks",
                    passed=False,
                    details="Test commands modified tracked project files",
                ).model_dump(mode="json")
            )
        result = {
            "passed": all(r["passed"] for r in results),
            "results": results,
            "fingerprint": after,
            "checked_at": now(),
            **({"cycle_id": cycle.cycle_id} if cycle else {}),
        }
        key = self._cycles().evidence_key("checks")
        self.storage.write(f"{key}/runs/{uuid4().hex}.json", result)
        self.storage.write(f"{key}/latest.json", result)
        return result

    def report(self, run_tests: bool = False) -> dict:
        from devbridge.cycles.models import CycleStatus

        cycles = self._cycles()
        cycle = cycles.current()
        if cycle and cycle.status == CycleStatus.completed:
            if issues := cycles.verify():
                raise DevBridgeError("; ".join(issues))
            return {
                **self.storage.read(f"{cycles.prefix(cycle.number)}/integration-report.json"),
                "historical": True,
            }
        validation = self.validate()
        if run_tests:
            checks = self.run_checks()
            # A test may have changed files; integration must see the resulting state.
            validation = self.validate()
        elif self.storage.exists(f"{cycles.evidence_key('checks')}/latest.json"):
            checks = self.storage.read(f"{cycles.evidence_key('checks')}/latest.json")
            expected = set(self.project.config.checks)
            actual = {r["name"] for r in checks["results"]}
            if (
                checks["fingerprint"] != self.fingerprint()
                or not expected.issubset(actual)
                or checks.get("legacy_evidence")
                or (cycle and checks.get("cycle_id") != cycle.cycle_id)
            ):
                checks = {
                    "passed": False,
                    "results": [],
                    "reason": "Tests are stale or incomplete; run devbridge test",
                }
        else:
            checks = {
                "passed": not self.project.config.checks,
                "results": [],
                "reason": "Checks have not been run; use devbridge test or report --run-tests",
                "fingerprint": self.fingerprint(),
            }
        tasks = TaskManager(self.project).list()
        if cycle:
            tasks = [t for t in tasks if t.id in cycle.task_ids]
        pending = [t.id for t in tasks if t.status != Status.done]
        result = {
            "project": self.project.config.name,
            "generated_at": now(),
            "integration_ready": validation["passed"] and checks["passed"] and not pending,
            "validation": validation,
            "tests": checks,
            "pending_tasks": pending,
            "tasks": [t.model_dump(mode="json") for t in tasks],
            "cycle_id": cycle.cycle_id if cycle else None,
            "cycle_number": cycle.number if cycle else None,
            "cycle_status": cycle.status.value if cycle else None,
            "git": GitAdapter(self.project.root).state()
            if GitAdapter.discover(self.project.root)
            else None,
            "contract_versions": {
                name: {"version": c["version"], "sha256": c["sha256"]}
                for name, c in ContractManager(self.project).registry().items()
            },
            "limitations": [
                "Local shared-directory state only; no computer synchronization",
                "Approvals are local declarations, not authenticated signatures",
                "JSON Schema compatibility is conservative; no semantic proof",
            ],
        }
        self.storage.write("reports/integration.json", result)
        lines = [
            f"# Integration: {result['project']}",
            "",
            f"Ready: {'YES' if result['integration_ready'] else 'NO'}",
            "",
            f"Generated: {result['generated_at']}",
            f"Cycle: {result['cycle_number'] or 'legacy'}; status: {result['cycle_status'] or 'unmigrated'}",
            "",
            "## Validation",
            "",
        ]
        lines += [f"- {issue}" for issue in validation["issues"]] or [
            "All validation gates passed."
        ]
        lines += ["", "## Tests", ""]
        for test in checks["results"]:
            lines += [
                f"- {test['name']}: {'PASS' if test['passed'] else 'FAIL'}",
                "",
                "```text",
                test["details"].replace("```", "'''"),
                "```",
                "",
            ]
        if "reason" in checks:
            lines.append(checks["reason"])
        lines += ["", "## Pending tasks", "", ", ".join(pending) or "None", "", "## Limits", ""] + [
            f"- {limit}" for limit in result["limitations"]
        ]
        self.storage.write_text("reports/integration.md", "\n".join(lines) + "\n")
        if cycle:
            prefix = cycles.prefix(cycle.number)
            attempt = uuid4().hex
            self.storage.write(f"{prefix}/attempts/{attempt}.json", result)
            self.storage.write_text(f"{prefix}/attempts/{attempt}.md", "\n".join(lines) + "\n")
            self.storage.write(f"{prefix}/reports/integration.json", result)
            self.storage.write_text(f"{prefix}/reports/integration.md", "\n".join(lines) + "\n")
        return result
