"""Three isolated worktrees, human-controlled merges, fresh integration evidence."""

from devbridge.config import Status
from devbridge.cycles import IntegrationCycleManager
from devbridge.integration.git import GitIntegrationManager
from devbridge.project import ProjectManager
from devbridge.tasks import TaskManager
from devbridge.version_control import GitAdapter
from devbridge.workspace import WorkspaceManager


def test_three_worktrees_integrate_without_copying_local_state(project, tmp_path):
    git = GitAdapter(project.root)
    git.initialize()
    git._run("config", "user.name", "Local test fixture")
    git._run("config", "user.email", "local@example.invalid")
    git._run("config", "core.autocrlf", "false")
    git._run("add", ".")
    git._run("commit", "-m", "Team baseline")
    base = git.resolve()
    cycles = IntegrationCycleManager(project)
    cycles.start()
    heads = {}
    for member, path in {
        "A": "apps/api/README.md",
        "B": "services/recognition/README.md",
        "C": "services/genealogy/README.md",
    }.items():
        location = tmp_path / f"member-{member}"
        git.add_worktree(location, member, f"T-{member}", base)
        local = ProjectManager(location)
        assert not (location / ".devbridge").exists()
        # Fresh checkout state is created locally; never copied from the integrator.
        GitIntegrationManager(local).prepare_workspace(f"T-{member}", base)
        tasks = TaskManager(local)
        tasks.claim(f"T-{member}", member)
        tasks.update(f"T-{member}", Status.ready)
        task = tasks.update(f"T-{member}", Status.in_progress)
        workspace = WorkspaceManager(local)
        workspace.snapshot(task)
        local.storage.write_text(path, f"Independent contribution {member}\n")
        assert workspace.check(task)["passed"]
        tasks.update(task.id, Status.review)
        tasks.update(task.id, Status.done)
        adapter = GitAdapter(location)
        adapter._run("add", ".")
        adapter._run("commit", "-m", f"Complete {task.id}")
        heads[member] = adapter.resolve()
        assert GitIntegrationManager(local).readiness(task.id, base)["passed"]
    manager = GitIntegrationManager(project)
    for member, head in heads.items():
        git._run("merge", "--no-ff", "-m", f"Integrate {member}", head)
        receipt = manager.record_task(f"T-{member}", head)
        assert receipt["git_revision"] == head
        assert receipt["github_review_verified"] is False
    result = cycles.close(run_tests=True)
    assert result["completed"], result["report"]
    assert result["cycle"]["git_revision"] == git.resolve()
    assert cycles.verify() == []
    # The next iteration contains done historical tasks and fresh task metadata.
    sealed = project.storage.read_bytes(".devbridge/cycles/0001/seal.json")
    cycles.start()
    tasks = TaskManager(project)
    tasks.follow_up("T-A", "T-A-2")
    cycles.add_task("T-A-2")
    tasks.follow_up("T-B", "T-B-2")  # Future backlog must not block this cycle.
    git._run("add", "tasks")
    git._run("commit", "-m", "Prepare next iteration")
    task_base = git.resolve()
    location = tmp_path / "member-A-2"
    git.add_worktree(location, "A", "T-A-2", task_base)
    local = ProjectManager(location)
    local_git = GitIntegrationManager(local)
    local_git.prepare_workspace("T-A-2", task_base)
    tasks = TaskManager(local)
    tasks.claim("T-A-2", "A")
    tasks.update("T-A-2", Status.ready)
    task = tasks.update("T-A-2", Status.in_progress)
    workspace = WorkspaceManager(local)
    workspace.snapshot(task)
    local.storage.write_text("apps/api/README.md", "Second iteration A\n")
    assert workspace.check(task)["passed"]
    tasks.update(task.id, Status.review)
    tasks.update(task.id, Status.done)
    adapter = GitAdapter(location)
    adapter._run("add", ".")
    adapter._run("commit", "-m", "Complete T-A-2")
    head = adapter.resolve()
    git._run("merge", "--no-ff", "-m", "Integrate next task", head)
    manager.record_task(task.id, head, task_base)
    result = cycles.close(run_tests=True)
    assert result["completed"], result["report"]
    assert cycles.verify() == []
    assert len(cycles.history()) == 2
    assert project.storage.read_bytes(".devbridge/cycles/0001/seal.json") == sealed
