import pytest
from typer.testing import CliRunner

from devbridge.cli import app
from devbridge.config import Status
from devbridge.contracts import digest
from devbridge.cycles import IntegrationCycleManager
from devbridge.errors import DevBridgeError
from devbridge.integration import IntegrationManager
from devbridge.integration.git import GitIntegrationManager
from devbridge.tasks import TaskManager
from devbridge.version_control import GitAdapter
from devbridge.workspace import WorkspaceManager


@pytest.fixture
def git_project(project):
    git = GitAdapter(project.root)
    git.initialize()
    git._run("config", "user.name", "Local fixture")
    git._run("config", "user.email", "local@example.invalid")
    git._run("config", "core.autocrlf", "false")
    git._run("add", ".")
    git._run("commit", "-m", "Initial project")
    return project, git


def test_sha_baseline_completion_history_and_stale_results(git_project):
    project, git = git_project
    cycles = IntegrationCycleManager(project)
    first = cycles.start(task_ids=[])
    assert first.baseline_git_revision == git.resolve()
    integration = IntegrationManager(project)
    assert integration.run_checks()["passed"]
    git._run("commit", "--allow-empty", "-m", "Same content, new revision")
    report = integration.report()
    assert not report["tests"]["passed"]
    assert "stale" in report["tests"]["reason"]
    closed = cycles.close(run_tests=True)
    assert closed["completed"]
    assert cycles.current().git_revision == git.resolve()
    sealed = project.storage.read_bytes(".devbridge/cycles/0001/seal.json")
    second = cycles.start()
    assert second.baseline_git_revision == closed["cycle"]["git_revision"]
    assert cycles.close(run_tests=True)["completed"]
    assert project.storage.read_bytes(".devbridge/cycles/0001/seal.json") == sealed
    assert len(cycles.history()) == 2
    assert cycles.verify() == []


def test_legacy_02_cycle_survives_and_can_bind_git(project):
    cycles = IntegrationCycleManager(project)
    first = cycles.start(task_ids=[])
    assert first.baseline_git_revision is None
    git = GitAdapter(project.root)
    git.initialize()
    git._run("config", "user.name", "Fixture")
    git._run("config", "user.email", "local@example.invalid")
    git._run("config", "core.autocrlf", "false")
    git._run("add", ".")
    git._run("commit", "-m", "Import 0.2 project")
    assert cycles.bind_git("HEAD").baseline_git_revision == git.resolve()
    assert cycles.bind_git("HEAD").cycle_id == first.cycle_id
    git._run("commit", "--allow-empty", "-m", "New commit")
    with pytest.raises(DevBridgeError, match="cannot be reset"):
        cycles.bind_git("HEAD")


def test_foreign_paths_and_unapproved_shared_contract(git_project):
    project, git = git_project
    TaskManager(project).claim("T-A", "A")
    git._run("add", ".")
    git._run("commit", "-m", "Assign task")
    git.create_task_branch("A", "T-A")
    git._run("checkout", "devbridge/A/T-A")
    project.storage.write_text("services/recognition/README.md", "foreign change\n")
    git._run("add", ".")
    git._run("commit", "-m", "Foreign module")
    result = GitIntegrationManager(project).readiness("T-A", "main")
    assert any("owned by another module" in issue for issue in result["issues"])
    contract = project.storage.read("contracts/Document.json")
    contract["description"] += " drift"
    project.storage.write("contracts/Document.json", contract)
    git._run("add", ".")
    git._run("commit", "-m", "Unapproved contract")
    result = GitIntegrationManager(project).readiness("T-A", "main")
    assert any("Unapproved contract change" in issue for issue in result["issues"])
    assert result["shared_changes"]


def test_shared_approvals_expire_for_new_commit(git_project):
    project, git = git_project
    tasks = TaskManager(project)
    task = tasks.claim("T-A", "A")
    task.allowed_paths.append("docs/architecture")
    project.storage.write("tasks/T-A.json", task.model_dump(mode="json"))
    git._run("add", ".")
    git._run("commit", "-m", "Allow shared document")
    git.create_task_branch("A", "T-A")
    git._run("checkout", "devbridge/A/T-A")
    project.storage.write_text("docs/architecture/overview.md", "Reviewed architecture\n")
    git._run("add", ".")
    git._run("commit", "-m", "Shared document")
    manager = GitIntegrationManager(project)
    assert not manager.readiness("T-A", "main")["passed"]
    for member in "ABC":
        manager.approve("T-A", member, "main")
    assert manager.readiness("T-A", "main")["passed"]
    assert manager.readiness("T-A", "main")["github_review_verified"] is False
    git._run("commit", "--allow-empty", "-m", "New revision")
    assert not manager.readiness("T-A", "main")["passed"]


def test_rewritten_contract_registry_cannot_hide_drift(git_project):
    project, git = git_project
    base = git.resolve()
    registry = project.storage.read("devbridge.contracts.lock.json")
    candidate = registry["Document"]["contract"]
    candidate["description"] += " silently replaced"
    registry["Document"]["sha256"] = digest(candidate)
    project.storage.write("contracts/Document.json", candidate)
    project.storage.write("devbridge.contracts.lock.json", registry)
    issues = git.contract_issues(project, base)
    assert any("every member" in issue for issue in issues)
    assert any("version" in issue for issue in issues)


def test_git_cli_and_offline_github(git_project):
    project, _ = git_project
    runner = CliRunner()
    prefix = ["--project", str(project.root)]
    for args in (
        ["git", "status"],
        ["git", "branches"],
        ["git", "worktrees"],
        ["github", "status", "owner/repo"],
    ):
        result = runner.invoke(app, prefix + args)
        assert result.exit_code == 0, result.output
    assert runner.invoke(app, prefix + ["git", "branch", "T-A", "--member", "B"]).exit_code == 2
    result = runner.invoke(app, prefix + ["github", "checks", "owner/repo", "a" * 40])
    assert result.exit_code == 2
    assert "disabled" in result.output


def test_dirty_cycle_cannot_close(git_project):
    project, _ = git_project
    cycles = IntegrationCycleManager(project)
    cycles.start(task_ids=[])
    project.storage.write_text("apps/api/README.md", "changed\n")
    result = cycles.close(run_tests=True)
    assert not result["completed"]
    assert any("clean" in issue for issue in result["report"]["validation"]["issues"])


def test_config_change_does_not_expand_original_ownership(git_project):
    project, git = git_project
    base = git.resolve()
    task = TaskManager(project).claim("T-A", "A")
    task.allowed_paths = ["services/recognition", "devbridge.yaml"]
    data = project.config.model_dump(mode="json")
    # Move the module's configured owner in the candidate, then try to claim its files.
    module = next(m for m in data["modules"] if m["id"] == "recognition")
    module["owner"] = "A"
    a, b = data["members"][0], data["members"][1]
    a["modules"].append("recognition")
    a["allowed_paths"].append("services/recognition")
    b["modules"].remove("recognition")
    b["allowed_paths"].remove("services/recognition")
    project.storage.write("devbridge.yaml", data)
    project.storage.write("tasks/T-A.json", task.model_dump(mode="json"))
    project.storage.write_text("services/recognition/README.md", "Wrong owner\n")
    from devbridge.project import ProjectManager

    result = git.readiness(ProjectManager(project.root), task, base)
    assert any("owned by another module" in issue for issue in result["issues"])


def test_git_prepare_preserves_existing_local_state(git_project):
    project, git = git_project
    baseline = project.storage.read_bytes(".devbridge/baseline.json")
    with pytest.raises(DevBridgeError, match="already exists"):
        GitIntegrationManager(project).prepare_workspace("T-A", git.resolve())
    assert project.storage.read_bytes(".devbridge/baseline.json") == baseline


def test_bind_git_rejects_mismatched_baseline(git_project):
    project, git = git_project
    cycles = IntegrationCycleManager(project)
    # Simulate an old optional Git field, preserving the saved original baseline.
    cycle = cycles.start(task_ids=[])
    data = cycle.model_dump(mode="json")
    data["baseline_git_revision"] = None
    project.storage.write(".devbridge/cycles/0001/manifest.json", data)
    project.storage.write_text("apps/api/README.md", "Other baseline\n")
    git._run("add", ".")
    git._run("commit", "-m", "Changed tree")
    with pytest.raises(DevBridgeError, match="does not match"):
        cycles.bind_git("HEAD")
    assert cycles.current().baseline_git_revision is None


def test_windows_autocrlf_worktree_uses_reproducible_blobs(git_project, tmp_path):
    project, git = git_project
    git._run("config", "core.autocrlf", "true")
    location = tmp_path / "windows-worktree"
    git.add_worktree(location, "A", "T-A")
    from devbridge.project import ProjectManager

    checkout = GitIntegrationManager(ProjectManager(location)).prepare_workspace("T-A", "HEAD")
    assert checkout["base_revision"] == git.resolve()
    assert b"\r\n" not in (location / "devbridge.yaml").read_bytes()


def test_ignored_output_cannot_be_attributed_to_accepted_git_sha(git_project):
    project, git = git_project
    cycles = IntegrationCycleManager(project)
    cycles.start(task_ids=["T-A"])
    tasks = TaskManager(project)
    tasks.claim("T-A", "A")
    tasks.update("T-A", Status.ready)
    task = tasks.update("T-A", Status.in_progress)
    workspace = WorkspaceManager(project)
    workspace.snapshot(task)
    project.storage.write_text("apps/api/local.log", "Ignored result is absent from commit\n")
    assert workspace.check(task)["passed"]
    tasks.update(task.id, Status.review)
    tasks.update(task.id, Status.done)
    git._run("add", "tasks")
    git._run("commit", "-m", "Task lifecycle only, result ignored")
    assert git.state()["clean"]
    report = IntegrationManager(project).report(run_tests=True)
    assert not report["integration_ready"]
    assert any("differ from Git HEAD" in issue for issue in report["validation"]["issues"])
