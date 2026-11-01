"""Project configuration, initialization and participant registry."""

from pathlib import Path

from devbridge.config import Member, ProjectConfig, safe_path
from devbridge.errors import DevBridgeError
from devbridge.storage import LocalStorage, StorageAdapter


class ProjectManager:
    def __init__(self, root: Path, storage: StorageAdapter | None = None):
        self.root = root.resolve()
        self.storage = storage or LocalStorage(self.root)
        self.config = ProjectConfig.model_validate(self.storage.read("devbridge.yaml"))

    def member(self, member_id: str) -> Member:
        for member in self.config.members:
            if member.id == member_id:
                return member
        raise DevBridgeError(f"Unknown member: {member_id}")

    def register(self, member: Member) -> None:
        with self.storage.transaction():
            from devbridge.cycles import IntegrationCycleManager

            IntegrationCycleManager(self).require_writable()
            current = ProjectConfig.model_validate(self.storage.read("devbridge.yaml"))
            if any(m.id.casefold() == member.id.casefold() for m in current.members):
                raise DevBridgeError(f"Member already exists: {member.id}")
            data = current.model_dump(mode="json")
            data["members"].append(member.model_dump(mode="json"))
            validated = ProjectConfig.model_validate(data)
            self.storage.write("devbridge.yaml", validated.model_dump(mode="json"))
            self.config = validated

    def documentation(self) -> dict[str, str]:
        result = {}
        for filename in self.config.documentation:
            path = safe_path(self.root, filename)
            if not path.is_file():
                raise DevBridgeError(f"Missing documentation: {filename}")
            result[filename] = path.read_text(encoding="utf-8-sig")
        return result

    @classmethod
    def initialize(cls, root: Path, name: str | None = None):
        from devbridge.contracts import ContractManager
        from devbridge.tasks import TaskManager
        from devbridge.templates.genealogy import project_files
        from devbridge.workspace import WorkspaceManager

        root = root.resolve()
        files = project_files(name)
        # Check every destination before writing anything; never overwrite an existing project.
        for key in [*files, ".devbridge", "devbridge.contracts.lock.json"]:
            if safe_path(root, key).exists():
                raise DevBridgeError(
                    f"Initialization would overwrite {key}; choose another directory"
                )
        storage = LocalStorage(root)
        with storage.transaction():
            for key, value in files.items():
                if isinstance(value, str):
                    storage.write_text(key, value)
                else:
                    storage.write(key, value)
            project = cls(root, storage)
            ContractManager(project).initialize()
            manager = TaskManager(project)
            for task in manager.list():
                task.contract_pins = ContractManager(project).pins(task.required_contracts)
                storage.write(f"tasks/{task.id}.json", task.model_dump(mode="json"))
            storage.write(".devbridge/baseline.json", WorkspaceManager(project).tree())
        return project
