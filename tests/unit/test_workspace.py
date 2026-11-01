import pytest

from devbridge.config import Status
from devbridge.errors import DevBridgeError
from devbridge.tasks import TaskManager
from devbridge.workspace import WorkspaceManager


def active(project, task_id="T-A", member="A"):
    tasks = TaskManager(project)
    tasks.claim(task_id, member)
    tasks.update(task_id, Status.ready)
    tasks.update(task_id, Status.in_progress)
    return tasks.get(task_id)


def test_new_modified_deleted_foreign_files_are_detected(project):
    task = active(project)
    workspace = WorkspaceManager(project)
    workspace.snapshot(task)
    (project.root / "apps/api/new.py").write_text("# allowed\n")
    (project.root / "apps/api/README.md").write_text("modified\n")
    (project.root / "apps/web/README.md").unlink()
    result = workspace.check(task)
    assert result["passed"]
    assert {c["kind"] for c in result["changes"]} == {"added", "modified", "deleted"}
    (project.root / "services/genealogy/new.py").write_text("# foreign\n")
    (project.root / "services/recognition/README.md").write_text("foreign modified\n")
    (project.root / "services/search/README.md").unlink()
    result = workspace.check(task)
    assert not result["passed"]
    assert len(result["conflicts"]) == 3
    assert {c["kind"] for c in result["changes"] if c["path"].startswith("services/")} == {
        "added",
        "modified",
        "deleted",
    }
    with pytest.raises(DevBridgeError, match="outside task"):
        TaskManager(project).update(task.id, Status.review)


def test_task_scope_narrows_member_scope_and_checkpoint_requires_replace(project):
    task = active(project)
    task.allowed_paths = ["apps/api"]
    project.storage.write("tasks/T-A.json", task.model_dump(mode="json"))
    workspace = WorkspaceManager(project)
    workspace.snapshot(task)
    (project.root / "apps/web/test.txt").write_text("wrong task\n")
    assert not workspace.check(task)["passed"]
    with pytest.raises(DevBridgeError, match="--replace"):
        workspace.snapshot(task)


def test_shared_resource_approval_is_bound_to_contents(project):
    task = active(project)
    task.allowed_paths.append("docs/architecture")
    project.storage.write("tasks/T-A.json", task.model_dump(mode="json"))
    workspace = WorkspaceManager(project)
    workspace.snapshot(task)
    document = project.root / "docs/architecture/overview.md"
    document.write_text(document.read_text(encoding="utf-8") + "\nShared edit\n", encoding="utf-8")
    assert not workspace.check(task)["passed"]
    for member in ["A", "B"]:
        workspace.approve(task, member)
    assert not workspace.check(task)["passed"]
    workspace.approve(task, "C")
    assert workspace.check(task)["passed"]
    document.write_text("changed after approval\n", encoding="utf-8")
    assert not workspace.check(task)["passed"]


def test_later_edit_and_unattributed_change_block_integration(project):
    task = active(project)
    workspace = WorkspaceManager(project)
    workspace.snapshot(task)
    path = project.root / "apps/api/README.md"
    path.write_text("approved\n")
    assert workspace.check(task)["passed"]
    assert not workspace.integration_issues(TaskManager(project).list())
    path.write_text("late unreviewed edit\n")
    issues = workspace.integration_issues(TaskManager(project).list())
    assert any("since validation" in i for i in issues)
    assert any("Unattributed" in i for i in issues)


def test_new_checkpoint_cannot_hide_old_foreign_edits(project):
    task = active(project)
    (project.root / "services/genealogy/README.md").write_text("changed before checkpoint\n")
    workspace = WorkspaceManager(project)
    workspace.snapshot(task)
    assert workspace.check(task)["passed"]
    assert any(
        "services/genealogy/README.md" in i
        for i in workspace.integration_issues(TaskManager(project).list())
    )
