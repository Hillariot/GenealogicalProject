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


class SemanticMetrics(BaseModel):
    busy_seconds: float = 0
    wait_seconds: float = 0
    generation_seconds: float = 0
    generation_calls: int = 0
    retries: int = 0


class SemanticReasons(BaseModel):
    absent: int = 0
    ambiguous: int = 0
    contradiction: int = 0
    identity_absent: int = 0
    identity_ambiguous: int = 0
    invalid_json: int = 0
    schema_violation: int = 0
    semantic_relation_id: int = 0
    unknown_participant: int = 0
    ambiguous_participant: int = 0
    invalid_reference: int = 0
    unconfirmed_relation: int = 0
    incomplete_participants: int = 0
    prior_conflict: int = 0


class SemanticProgress(BaseModel):
    # Explicit allowlist. No source, opaque key, operation id, prompt or endpoint URL.
    phase: Literal[
        "segmentation",
        "restoring",
        "extraction",
        "grounding",
        "review",
        "identity",
        "projection",
        "waiting",
        "continuation",
        "completed",
        "partial",
        "interrupted",
        "cancelled",
    ]
    completed: int = 0
    total: int = 0
    covered: int = 0
    chars: int = 0
    candidates: int = 0
    checked_people: int = 0
    checked_claims: int = 0
    mass_absent: int = 0
    mentions: int = 0
    final_mentions: int | None = None
    final_facts: int | None = None
    final_links: int | None = None
    reason_counts: SemanticReasons | None = None
    metrics: SemanticMetrics | None = None
    facts: int = 0
    links: int = 0
    available: int = 0
    seconds: float = 0
    active_seconds: float = 0
    active_seconds_partial: bool = False
    cycles: int = 0
    restored: int = 0
    restored_completed: int = 0
    retry_pending: int = 0
    exhausted_reason: Literal["calls", "tokens", "cycles", "stalls", "splits"] | None = None
    calls: int = 0
    tokens: int = 0
    stalls: int = 0


class RelationshipProgress(BaseModel):
    phase: Literal["running", "completed", "partial", "cancelled"]
    scope: Literal["document", "pages"] | None = None
    participants: int | None = None
    groups_total: int | None = None
    groups_completed: int | None = None
    restored_groups: int | None = None
    relationships: int | None = None
    seconds: float | None = None
    reason: (
        Literal[
            "pages",
            "participants",
            "input_bytes",
            "reviewed_edges",
            "confirmed_inputs",
            "max_participants",
            "max_context_bytes",
            "max_evidence",
            "max_hypotheses",
            "time_budget",
            "pair_evidence",
        ]
        | None
    ) = None
    actual: float | None = None
    limit: float | None = None


class JobRead(BaseModel):
    semantic_progress: SemanticProgress | None = None
    relationship_progress: RelationshipProgress | None = None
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
