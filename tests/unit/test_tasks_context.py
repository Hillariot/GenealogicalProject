import pytest

from devbridge.agents import AgentContextManager
from devbridge.config import Status, Task
from devbridge.errors import DevBridgeError
from devbridge.tasks import TaskManager


def test_claim_direction_and_transitions(project):
    manager = TaskManager(project)
    with pytest.raises(DevBridgeError, match="mismatch"):
        manager.claim("T-A", "B")
    assert manager.claim("T-A", "A").assignee == "A"
    with pytest.raises(DevBridgeError, match="already assigned"):
        manager.claim("T-A", "B")
    with pytest.raises(DevBridgeError, match="Invalid status"):
        manager.update("T-A", Status.done)
    manager.update("T-A", Status.ready)
    manager.update("T-A", Status.in_progress)
    with pytest.raises(DevBridgeError, match="Cannot read"):
        manager.update("T-A", Status.review)


def test_dependencies_gate_activation(project):
    manager = TaskManager(project)
    task = Task(
        id="T-dependent",
        title="Dependent",
        description="Wait for Platform",
        assignee="B",
        direction="recognition",
        dependencies=["T-A"],
        allowed_paths=["services/recognition"],
        completion_criteria=["Done"],
    )
    manager.create(task)
    with pytest.raises(DevBridgeError, match="dependency T-A is not done"):
        manager.update(task.id, Status.ready)
    with pytest.raises(ValueError, match="Unknown dependency"):
        manager.create(task.model_copy(update={"id": "T-unknown", "dependencies": ["Missing"]}))


def test_manually_edited_cycle_is_rejected(project):
    for task_id, dependency in [("T-A", "T-B"), ("T-B", "T-A")]:
        data = project.storage.read(f"tasks/{task_id}.json")
        data["dependencies"] = [dependency]
        project.storage.write(f"tasks/{task_id}.json", data)
    with pytest.raises(ValueError, match="cycle"):
        TaskManager(project).list()


def test_task_cannot_claim_parent_of_allowed_path(project):
    manager = TaskManager(project)
    task = manager.get("T-A").model_copy(update={"id": "T-wide", "allowed_paths": ["apps"]})
    with pytest.raises(DevBridgeError, match="exceed"):
        manager.create(task)


def test_context_live_data_includes_documents_contracts_and_dependencies(project):
    manager = TaskManager(project)
    manager.claim("T-B", "B")
    text = AgentContextManager(project).generate("T-B")
    for expected in [
        "Recognition",
        "T-B",
        "services/recognition",
        "SHA-256",
        "PersonMention",
        "Исходный текст",
        "Document",
    ]:
        assert expected in text
    path = project.root / "docs/requirements.md"
    path.write_text(
        path.read_text(encoding="utf-8") + "\nНовое требование из ТЗ\n", encoding="utf-8"
    )
    assert "Новое требование из ТЗ" in AgentContextManager(project).generate("T-B")


def test_task_id_filename_mismatch(project):
    data = project.storage.read("tasks/T-A.json")
    data["id"] = "Other"
    project.storage.write("tasks/T-A.json", data)
    with pytest.raises(DevBridgeError, match="mismatch"):
        TaskManager(project).list()


def test_done_task_can_reopen_to_refresh_stale_contract(project):
    from devbridge.contracts import ContractManager
    from devbridge.workspace import WorkspaceManager

    manager = TaskManager(project)
    task = manager.get("T-A")
    task.required_checks = []  # This regression exercises lifecycle gates, not subprocess checks.
    project.storage.write("tasks/T-A.json", task.model_dump(mode="json"))
    manager.claim(task.id, "A")
    manager.update(task.id, Status.ready)
    manager.update(task.id, Status.in_progress)
    WorkspaceManager(project).snapshot(manager.get(task.id))
    manager.update(task.id, Status.review)
    manager.update(task.id, Status.done)
    candidate = project.storage.read("contracts/Document.json")
    candidate["version"] = "1.0.1"
    project.storage.write("contracts/Document.json", candidate)
    contracts = ContractManager(project)
    contracts.propose("Document")
    for member in ("A", "B", "C"):
        contracts.approve("Document", member)
    contracts.accept("Document")
    with pytest.raises(DevBridgeError, match="stale contract"):
        manager.update(task.id, Status.ready)
    manager.update(task.id, Status.blocked)
    manager.sync_contracts(task.id)
    assert manager.update(task.id, Status.ready).status == Status.ready
