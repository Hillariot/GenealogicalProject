"""Actual local cycle gates and fault injection; no remote services or fake approvals."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from typer.testing import CliRunner

from devbridge.cli import app
from devbridge.config import Status, Task
from devbridge.cycles import IntegrationCycleManager
from devbridge.cycles.models import CycleStatus
from devbridge.errors import DevBridgeError
from devbridge.integration import IntegrationManager
from devbridge.project import ProjectManager
from devbridge.tasks import TaskManager
from devbridge.workspace import WorkspaceManager


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A real project with a lightweight *trusted* subprocess check for cycle mechanics.

    The configuration is chosen before initialization, never by resetting a baseline.
    The separate three-cycle e2e/demo exercises the original contract-module subprocess.
    """
    from devbridge.templates import genealogy

    original = genealogy.project_files

    def files(name=None):
        result = original(name)
        result["devbridge.yaml"]["checks"]["stub-demo"]["argv"] = [
            "{python}",
            "-c",
            "import json; assert json.loads('{\"passed\": true}')[\"passed\"]; print('cycle fixture checked')",
        ]
        return result

    monkeypatch.setattr(genealogy, "project_files", files)
    return ProjectManager.initialize(tmp_path / "project")


def activate(project, task_id, member):
    manager = TaskManager(project)
    task = manager.get(task_id)
    # Unit cycle tests exercise the real project-wide check at close, rather than
    # repeating that subprocess at each individual transition as the full demo does.
    task.required_checks = []
    project.storage.write(f"tasks/{task.id}.json", task.model_dump(mode="json"))
    manager.claim(task_id, member)
    manager.update(task_id, Status.ready)
    manager.update(task_id, Status.in_progress)
    return manager.get(task_id)


def complete(project, task_id, member, path):
    manager, workspace = TaskManager(project), WorkspaceManager(project)
    task = activate(project, task_id, member)
    workspace.snapshot(task)
    file = project.root / path
    file.write_text(
        file.read_text(encoding="utf-8") + f"\nReviewed fixture {task_id}\n", encoding="utf-8"
    )
    assert workspace.check(task)["passed"]
    manager.update(task_id, Status.review)
    manager.update(task_id, Status.done)


def complete_team(project):
    for member, path in {
        "A": "apps/api/README.md",
        "B": "services/recognition/README.md",
        "C": "services/genealogy/README.md",
    }.items():
        complete(project, f"T-{member}", member, path)


def closed_first(project):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    complete_team(project)
    assert cycles.close(run_tests=True)["completed"]
    return cycles


def archive_bytes(project, number):
    prefix = IntegrationCycleManager.prefix(number)
    return {key: project.storage.read_bytes(key) for key in project.storage.files(prefix)}


def test_two_cycles_same_paths_new_baseline_and_dependency(project):
    cycles = closed_first(project)
    before = archive_bytes(project, 1)
    accepted = project.storage.read(f"{cycles.prefix(1)}/final-state.json")
    second = cycles.start(name="Second", description="Improve accepted modules")
    with pytest.raises(DevBridgeError, match="Archived task"):
        TaskManager(project).save(TaskManager(project).get("T-A").model_copy(update={"id": "t-a"}))
    assert cycles.baseline() == accepted["files"]
    assert not cycles.verify()
    assert not WorkspaceManager(project).integration_issues([])
    tasks = TaskManager(project)
    for member, path in {
        "A": "apps/api/README.md",
        "B": "services/recognition/README.md",
        "C": "services/genealogy/README.md",
    }.items():
        task = tasks.follow_up(f"T-{member}", f"T-{member}-2")
        assert task.origin_task_id == f"T-{member}"
        assert not tasks.dependency_issues(task)
        cycles.add_task(task.id)
        complete(project, task.id, member, path)
    # Future backlog tasks never become required just by existing in tasks/.
    future = Task(
        id="T-future",
        title="Future",
        description="Not part of cycle two",
        direction="platform",
        allowed_paths=["apps/api"],
        completion_criteria=["Later"],
    )
    tasks.create(future)
    result = cycles.close(run_tests=True)
    assert result["completed"] and result["cycle"]["number"] == second.number == 2
    assert tasks.get(future.id).status == Status.backlog
    assert archive_bytes(project, 1) == before
    assert not cycles.verify()


def test_modified_file_after_check_blocks_close(project):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    complete_team(project)
    path = project.root / "apps/api/README.md"
    path.write_text(path.read_text(encoding="utf-8") + "unreviewed", encoding="utf-8")
    result = cycles.close(run_tests=True)
    assert not result["completed"]
    assert any("since validation" in issue for issue in result["report"]["validation"]["issues"])
    assert cycles.current().status == CycleStatus.failed


def test_unapproved_shared_contract_blocks_close(project):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    complete_team(project)
    contract = project.storage.read("contracts/Document.json")
    contract["description"] += " unsigned edit"
    project.storage.write("contracts/Document.json", contract)
    result = cycles.close(run_tests=True)
    assert not result["completed"]
    assert any("Unapproved contract" in issue for issue in result["report"]["validation"]["issues"])


def test_in_progress_task_and_second_start_are_rejected(project):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    activate(project, "T-A", "A")
    with pytest.raises(DevBridgeError, match="not completed"):
        cycles.start()
    result = cycles.close(run_tests=True)
    assert not result["completed"] and "T-A" in result["report"]["pending_tasks"]


def test_repeated_close_and_closed_report_never_rewrite_archive(project):
    cycles = closed_first(project)
    before = archive_bytes(project, 1)
    with pytest.raises(DevBridgeError, match="completed"):
        cycles.close(run_tests=True)
    assert IntegrationManager(project).report()["historical"]
    assert archive_bytes(project, 1) == before
    with pytest.raises(DevBridgeError, match="completed"):
        WorkspaceManager(project).snapshot(TaskManager(project).get("T-A"), replace=True)


def test_interrupted_close_recovers_without_losing_evidence(project, monkeypatch):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    complete_team(project)
    original = project.storage.write_bytes
    fired = False

    def fail_once(key, value):
        nonlocal fired
        if key.endswith("/integration-report.json") and not fired:
            fired = True
            scratch = project.root / f"{cycles.prefix(1)}/.integration-report.json.interrupted.tmp"
            scratch.write_bytes(b"incomplete atomic-write staging data")
            raise OSError("simulated interrupted archive write")
        return original(key, value)

    monkeypatch.setattr(project.storage, "write_bytes", fail_once)
    with pytest.raises(OSError, match="interrupted archive"):
        cycles.close(run_tests=True)
    assert cycles.journal.pending()
    with pytest.raises(DevBridgeError, match="recover"):
        TaskManager(project).update("T-A", Status.ready)
    monkeypatch.setattr(project.storage, "write_bytes", original)
    assert len(cycles.recover()) == 1
    assert cycles.current().status == CycleStatus.completed
    assert not cycles.verify()
    assert cycles.recover() == []


def test_migration_preserves_legacy_baseline_tasks_receipts_and_checks(project):
    complete_team(project)  # Legacy mode, no cycle command called yet.
    IntegrationManager(project).report(run_tests=True)
    originals = {
        key: project.storage.read_bytes(key)
        for key in [
            ".devbridge/baseline.json",
            "devbridge.contracts.lock.json",
            *project.storage.keys("tasks"),
            *project.storage.files(".devbridge/receipts"),
            *project.storage.files(".devbridge/reviews"),
            *project.storage.files(".devbridge/snapshots"),
            *project.storage.files(".devbridge/checks"),
            *project.storage.files("reports"),
        ]
    }
    cycles = IntegrationCycleManager(project)
    first = cycles.migrate()
    assert first.status == CycleStatus.active
    assert cycles.migrate().cycle_id == first.cycle_id
    assert all(project.storage.read_bytes(key) == data for key, data in originals.items())
    backups = project.storage.files(".devbridge/migrations")
    for key, data in originals.items():
        assert any(
            k.endswith("/backup/" + key) and project.storage.read_bytes(k) == data for k in backups
        )
    assert not cycles.close()[
        "completed"
    ]  # Old cached tests are preserved, never relabelled fresh.
    assert cycles.close(run_tests=True)["completed"]
    assert not cycles.verify()


def test_archive_and_live_historical_task_tampering_detected(project):
    cycles = closed_first(project)
    saved = project.storage.read("tasks/T-A.json")
    altered = {**saved, "title": "tampered"}
    project.storage.write("tasks/T-A.json", altered)
    assert any("Archived task modified" in issue for issue in cycles.verify())
    with pytest.raises(DevBridgeError):
        cycles.start()
    project.storage.write("tasks/T-A.json", saved)
    key = f"{cycles.prefix(1)}/baseline.json"
    baseline = project.storage.read(key)
    baseline["apps/api/README.md"] = "f" * 64
    project.storage.write(key, baseline)
    assert any(
        "archive" in issue.lower() or "baseline" in issue.lower() for issue in cycles.verify()
    )


def test_two_concurrent_closes_commit_exactly_once(project):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    complete_team(project)

    def close():
        try:
            return IntegrationCycleManager(project).close(run_tests=True)["completed"]
        except DevBridgeError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: close(), range(2))) == [False, True]
    assert len(cycles.history()) == 1
    assert not cycles.verify()


def test_receipt_from_previous_cycle_is_not_new_evidence(project):
    cycles = closed_first(project)
    old = project.storage.read(f"{cycles.prefix(1)}/receipts/T-A.json")
    cycles.start()
    task = TaskManager(project).follow_up("T-A", "T-A-next")
    cycles.add_task(task.id)
    task = activate(project, task.id, "A")
    WorkspaceManager(project).snapshot(task)
    old["task_id"] = task.id
    project.storage.write(WorkspaceManager(project).key("receipts", task.id), old)
    assert any("Stale" in issue for issue in IntegrationManager(project).validate()["issues"])


def test_tree_change_between_validation_and_commit_is_rejected(project, monkeypatch):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    complete_team(project)
    original = cycles.journal.execute

    def race(kind, writes, guard, current_guard):
        (project.root / "apps/api/race.txt").write_text("late external write", encoding="utf-8")
        return original(kind, writes, guard, current_guard)

    monkeypatch.setattr(cycles.journal, "execute", race)
    with pytest.raises(DevBridgeError, match="changed"):
        cycles.close(run_tests=True)
    assert cycles.journal.pending()
    assert cycles.catalog().cycles[-1].seal_hash is None


def test_active_baseline_cannot_be_reset(project):
    cycles = IntegrationCycleManager(project)
    cycle = cycles.start()
    key = f"{cycles.prefix(cycle.number)}/baseline.json"
    data = project.storage.read(key)
    data["apps/api/new.py"] = "f" * 64
    project.storage.write(key, data)
    assert cycles.verify()
    with pytest.raises(DevBridgeError, match="baseline"):
        TaskManager(project).claim("T-A", "A")
    legacy = ProjectManager.initialize(project.root.parent / "invalid-legacy")
    corrupt = legacy.storage.read(".devbridge/baseline.json")
    corrupt["apps/api/README.md"] = "X" * 64
    legacy.storage.write(".devbridge/baseline.json", corrupt)
    before = legacy.storage.read_bytes(".devbridge/baseline.json")
    with pytest.raises(DevBridgeError, match="Invalid legacy baseline"):
        IntegrationCycleManager(legacy).migrate()
    assert legacy.storage.read_bytes(".devbridge/baseline.json") == before
    assert not legacy.storage.exists(".devbridge/cycles/current.json")


def test_cycle_cli_help_and_migration(project):
    runner = CliRunner()
    prefix = ["--project", str(project.root)]
    for name in (
        "start",
        "status",
        "close",
        "history",
        "show",
        "verify",
        "recover",
        "migrate",
        "add-task",
    ):
        assert runner.invoke(app, [*prefix, "cycle", name, "--help"]).exit_code == 0
    assert runner.invoke(app, [*prefix, "cycle", "start", "--name", "First"]).exit_code == 0
    for args in (["status"], ["history"], ["show", "1"], ["verify"]):
        result = runner.invoke(app, [*prefix, "cycle", *args])
        assert result.exit_code == 0, result.output
    assert runner.invoke(app, [*prefix, "cycle", "close"]).exit_code == 1


def test_interrupted_migration_recovers_and_remains_idempotent(project, monkeypatch):
    cycles = IntegrationCycleManager(project)
    before = project.storage.read_bytes(".devbridge/baseline.json")
    original = project.storage.write_bytes

    def fail(key, value):
        if key == f"{cycles.prefix(1)}/baseline.json":
            raise OSError("interrupted migration")
        return original(key, value)

    monkeypatch.setattr(project.storage, "write_bytes", fail)
    with pytest.raises(OSError, match="migration"):
        cycles.migrate()
    monkeypatch.setattr(project.storage, "write_bytes", original)
    assert cycles.recover()
    assert cycles.current().status == CycleStatus.active
    assert project.storage.read_bytes(".devbridge/baseline.json") == before
    assert cycles.migrate().number == 1
    assert len(cycles.history()) == 1


def test_missing_catalog_never_reverts_to_legacy(project):
    cycles = IntegrationCycleManager(project)
    cycles.start()
    key = project.storage.path(".devbridge/cycles/current.json")
    key.rename(key.with_suffix(".missing"))  # Retain the bytes while simulating catalog loss.
    assert cycles.verify()
    with pytest.raises(DevBridgeError, match="catalog missing"):
        TaskManager(project).claim("T-A", "A")
