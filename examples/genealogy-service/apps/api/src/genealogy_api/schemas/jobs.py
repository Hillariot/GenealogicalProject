from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

JobKind = Literal["recognition", "extraction", "genealogy", "integration"]
JobStatus = Literal["queued", "running", "completed", "failed"]


class ProcessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: JobKind = "recognition"


class AttemptRead(BaseModel):
    id: str
    attempt_number: int
    status: JobStatus
    stage: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    failure_code: str | None


class JobRead(BaseModel):
    pipeline_status: Literal["incomplete_module_c"] = "incomplete_module_c"
    id: str
    document_id: str
    kind: JobKind
    status: JobStatus
    stage: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    attempt_count: int
    max_attempts: int
    processing_enabled: bool
    rerun_requested: bool
    dispatch_error: str | None = None
    attempts: list[AttemptRead]
