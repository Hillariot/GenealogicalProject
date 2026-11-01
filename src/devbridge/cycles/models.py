"""Persisted cycle records; no project-specific entity names."""

from enum import StrEnum
from typing import Any

from pydantic import Field, model_validator

from devbridge.config import CheckResult, ContractPin, Identifier, Model, now

SHA = r"^[a-f0-9]{64}$"


class CycleStatus(StrEnum):
    created = "created"
    active = "active"
    validating = "validating"
    completed = "completed"
    failed = "failed"


class IntegrationCycle(Model):
    cycle_id: Identifier
    number: int = Field(ge=1)
    name: str = Field(min_length=1)
    description: str = ""
    status: CycleStatus = CycleStatus.created
    created_at: str = Field(default_factory=now)
    started_at: str | None = None
    completed_at: str | None = None
    baseline_id: Identifier
    baseline_hash: str = Field(pattern=SHA)
    task_ids: list[Identifier] = Field(default_factory=list)
    contract_versions: dict[str, ContractPin] = Field(default_factory=dict)
    test_results: list[CheckResult] = Field(default_factory=list)
    integration_report: dict[str, Any] | None = None
    final_state_hash: str | None = Field(default=None, pattern=SHA)
    previous_cycle_id: Identifier | None = None
    previous_seal_hash: str | None = Field(default=None, pattern=SHA)
    errors: list[str] = Field(default_factory=list)
    migrated_from: str | None = None
    baseline_git_revision: str | None = Field(
        default=None, pattern=r"^[a-f0-9]{40}([a-f0-9]{24})?$"
    )
    git_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}([a-f0-9]{24})?$")

    @model_validator(mode="after")
    def coherent(self):
        if len(set(self.task_ids)) != len(self.task_ids):
            raise ValueError("Duplicate cycle task")
        if self.status == CycleStatus.completed and (
            not self.completed_at or not self.final_state_hash or not self.integration_report
        ):
            raise ValueError("Completed cycle requires a sealed final state and report")
        return self


class CycleReference(Model):
    number: int = Field(ge=1)
    cycle_id: Identifier
    seal_hash: str | None = Field(default=None, pattern=SHA)


class CycleCatalog(Model):
    format_version: int = Field(default=2, ge=2, le=2)
    current_number: int = Field(ge=1)
    cycles: list[CycleReference] = Field(min_length=1)

    @model_validator(mode="after")
    def ordered(self):
        if [c.number for c in self.cycles] != list(range(1, len(self.cycles) + 1)):
            raise ValueError("Cycle history is not sequential")
        if self.current_number != len(self.cycles):
            raise ValueError("Current cycle is not the last history entry")
        if len({c.cycle_id for c in self.cycles}) != len(self.cycles):
            raise ValueError("Duplicate cycle identifier")
        return self
