"""Strict configuration and persisted data models."""

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from devbridge.errors import DevBridgeError

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
Version = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")]


def now() -> str:
    return datetime.now(UTC).isoformat()


def relative_path(value: str) -> str:
    value = value.replace("\\", "/").rstrip("/")
    if (
        not value
        or PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).drive
        or any(p in {"", ".", ".."} for p in value.split("/"))
        or any(c in value for c in ':*?"<>|\x00\n\r')
    ):
        raise ValueError(f"Unsafe relative path: {value!r}")
    return value


def within(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def safe_path(root: Path, value: str) -> Path:
    candidate = root / relative_path(value)
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise DevBridgeError(f"Path escapes project root: {value}")
    return candidate


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Member(Model):
    id: Identifier
    role: str = Field(min_length=1)
    direction: Identifier
    modules: list[Identifier] = Field(default_factory=list)
    allowed_paths: list[str] = Field(min_length=1)

    @field_validator("allowed_paths")
    @classmethod
    def paths(cls, paths: list[str]) -> list[str]:
        return [relative_path(p) for p in paths]


class Module(Model):
    id: Identifier
    path: str
    owner: Identifier
    dependencies: list[Identifier] = Field(default_factory=list)

    @field_validator("path")
    @classmethod
    def path_value(cls, value: str) -> str:
        return relative_path(value)


class CheckCommand(Model):
    argv: list[str] = Field(min_length=1)
    timeout_seconds: int = Field(default=60, ge=1, le=3600)

    @field_validator("argv")
    @classmethod
    def args(cls, value: list[str]) -> list[str]:
        if any(not arg or "\x00" in arg for arg in value):
            raise ValueError("Command arguments must be nonempty and contain no NUL")
        return value


class ProjectConfig(Model):
    schema_version: int = Field(default=1, ge=1, le=1)
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    requirements: list[str] = Field(min_length=1)
    architecture_rules: list[str] = Field(min_length=1)
    members: list[Member] = Field(min_length=1)
    modules: list[Module] = Field(min_length=1)
    shared_paths: list[str] = Field(
        default_factory=lambda: [
            "contracts",
            "packages/models",
            "docs/architecture",
            "devbridge.yaml",
            "devbridge.contracts.lock.json",
        ]
    )
    documentation: list[str] = Field(
        default_factory=lambda: ["docs/requirements.md", "docs/architecture/overview.md"]
    )
    required_files: list[str] = Field(default_factory=lambda: ["AGENTS.md", "docs/requirements.md"])
    checks: dict[Identifier, CheckCommand] = Field(default_factory=dict)

    @field_validator("shared_paths", "documentation", "required_files")
    @classmethod
    def paths(cls, value: list[str]) -> list[str]:
        return [relative_path(p) for p in value]

    @model_validator(mode="after")
    def references(self):
        # This policy also applies to 0.2 configurations that list shared paths explicitly.
        for path in ("devbridge.yaml", "devbridge.contracts.lock.json"):
            if path not in self.shared_paths:
                self.shared_paths.append(path)
        members = {m.id: m for m in self.members}
        modules = {m.id: m for m in self.modules}
        if len({m.id.casefold() for m in self.members}) != len(self.members) or len(
            {m.id.casefold() for m in self.modules}
        ) != len(self.modules):
            raise ValueError("Duplicate member or module ID")
        for member in self.members:
            for module_id in member.modules:
                if module_id not in modules or modules[module_id].owner != member.id:
                    raise ValueError(f"Invalid module ownership: {member.id}/{module_id}")
            for other in self.members:
                if other.id != member.id:
                    for a in member.allowed_paths:
                        for b in other.allowed_paths:
                            if within(a.casefold(), b.casefold()) or within(
                                b.casefold(), a.casefold()
                            ):
                                raise ValueError(f"Overlapping member paths: {a}, {b}")
            for path in member.allowed_paths:
                if any(
                    within(path.casefold(), s.casefold()) or within(s.casefold(), path.casefold())
                    for s in self.shared_paths
                ):
                    raise ValueError(f"Shared path must not have an exclusive owner: {path}")
        for module in self.modules:
            if module.owner not in members or module.id not in members[module.owner].modules:
                raise ValueError(f"Unknown/inconsistent module owner: {module.id}")
            if not any(within(module.path, p) for p in members[module.owner].allowed_paths):
                raise ValueError(f"Module path outside owner's area: {module.id}")
            if any(d not in modules for d in module.dependencies):
                raise ValueError(f"Unknown module dependency: {module.id}")
        check_cycles({m.id: m.dependencies for m in self.modules})
        return self


def check_cycles(graph: dict[str, list[str]]) -> None:
    active, visited = set(), set()

    def visit(node: str) -> None:
        if node in active:
            raise ValueError(f"Dependency cycle at {node}")
        if node in visited:
            return
        active.add(node)
        for dep in graph.get(node, []):
            if dep not in graph:
                raise ValueError(f"Unknown dependency: {dep}")
            visit(dep)
        active.remove(node)
        visited.add(node)

    for node in graph:
        visit(node)


class Status(StrEnum):
    backlog = "backlog"
    ready = "ready"
    in_progress = "in_progress"
    blocked = "blocked"
    review = "review"
    done = "done"


class ContractPin(Model):
    version: Version
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class CheckResult(Model):
    name: str
    passed: bool
    details: str = ""
    checked_at: str = Field(default_factory=now)


class Task(Model):
    id: Identifier
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    assignee: Identifier | None = None
    direction: Identifier
    priority: int = Field(default=2, ge=1, le=5)
    status: Status = Status.backlog
    dependencies: list[Identifier] = Field(default_factory=list)
    allowed_paths: list[str] = Field(min_length=1)
    required_contracts: list[Identifier] = Field(default_factory=list)
    contract_pins: dict[str, ContractPin] = Field(default_factory=dict)
    completion_criteria: list[str] = Field(min_length=1)
    required_checks: list[Identifier] = Field(default_factory=list)
    check_results: list[CheckResult] = Field(default_factory=list)
    updated_at: str = Field(default_factory=now)
    cycle_id: Identifier | None = None
    origin_task_id: Identifier | None = None

    @field_validator("allowed_paths")
    @classmethod
    def paths(cls, value: list[str]) -> list[str]:
        return [relative_path(p) for p in value]

    @model_validator(mode="after")
    def unique(self):
        for key in ("dependencies", "required_contracts", "allowed_paths", "required_checks"):
            values = getattr(self, key)
            if len(values) != len(set(values)):
                raise ValueError(f"Duplicate {key}")
        if self.id in self.dependencies:
            raise ValueError("A task cannot depend on itself")
        return self


class Contract(Model):
    name: Identifier
    version: Version
    description: str = Field(min_length=1)
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    examples: dict[str, list[Any]]

    @model_validator(mode="after")
    def examples_exist(self):
        if set(self.examples) != {"input", "output"} or not all(self.examples.values()):
            raise ValueError("Contract needs nonempty input and output examples")
        return self
