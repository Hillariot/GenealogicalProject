import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from devbridge.config import ProjectConfig, Task, relative_path
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager
from devbridge.storage import LocalStorage
from devbridge.tasks import TaskManager


@pytest.mark.parametrize(
    "path",
    [
        "../other",
        "/etc/passwd",
        "C:\\data",
        "C:relative",
        "a/../b",
        "a//b",
        ".",
        "",
        "a:*",
        "a\nfile",
    ],
)
def test_unsafe_paths(path):
    with pytest.raises(ValueError):
        relative_path(path)


def test_cross_platform_paths():
    assert relative_path("apps\\api\\") == "apps/api"


def test_overlapping_ownership_and_module_cycles(project):
    data = project.config.model_dump(mode="json")
    data["members"][1]["allowed_paths"].append("apps/api/sub")
    with pytest.raises(ValidationError, match="Overlapping"):
        ProjectConfig.model_validate(data)
    data = project.config.model_dump(mode="json")
    data["modules"][3]["dependencies"] = ["api"]
    with pytest.raises(ValidationError, match="cycle"):
        ProjectConfig.model_validate(data)


def test_initialization_never_overwrites(tmp_path):
    root = tmp_path / "existing"
    root.mkdir()
    (root / "README.md").write_text("keep", encoding="utf-8")
    with pytest.raises(DevBridgeError, match="overwrite"):
        ProjectManager.initialize(root)
    assert (root / "README.md").read_text() == "keep"
    assert not (root / "devbridge.yaml").exists()


def test_atomic_failure_keeps_previous_file(tmp_path, monkeypatch):
    storage = LocalStorage(tmp_path)
    storage.write("value.json", {"old": True})

    def fail(*args):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("devbridge.storage.os.replace", fail)
    with pytest.raises(OSError):
        storage.write("value.json", {"new": True})
    assert storage.read("value.json") == {"old": True}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["value.json"]


def test_task_command_injection_is_rejected(project):
    data = TaskManager(project).get("T-A").model_dump(mode="json")
    data["command"] = "echo unsafe"
    with pytest.raises(ValidationError, match="Extra inputs"):
        Task.model_validate(data)


def test_concurrent_create_serializes(project):
    data = TaskManager(project).get("T-A").model_dump(mode="json")
    data["id"] = "T-new"

    def create():
        try:
            TaskManager(project).create(Task.model_validate(data))
            return "created"
        except DevBridgeError:
            return "duplicate"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: create(), range(2))) == ["created", "duplicate"]
    assert (
        json.loads((project.root / "tasks/T-new.json").read_text(encoding="utf-8"))["id"] == "T-new"
    )


def test_invalid_yaml_is_actionable(tmp_path):
    (tmp_path / "broken.yaml").write_text("value: [", encoding="utf-8")
    with pytest.raises(DevBridgeError, match="Cannot read"):
        LocalStorage(tmp_path).read("broken.yaml")


def test_member_registration(project):
    from devbridge.config import Member

    member = Member(
        id="D", role="Research", direction="research", allowed_paths=["services/research"]
    )
    project.register(member)
    assert ProjectManager(project.root).member("D").modules == []
    with pytest.raises(DevBridgeError, match="already exists"):
        project.register(member)


def test_case_colliding_task_ids_cannot_overwrite_on_windows(project):
    manager = TaskManager(project)
    task = manager.get("T-A").model_copy(update={"id": "t-a"})
    with pytest.raises(DevBridgeError, match="already exists"):
        manager.create(task)
    assert manager.get("T-A").id == "T-A"
