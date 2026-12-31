from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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


class ReviewLocation(BaseModel):
    # The source stays in the authorized extraction artifact.
    kind: Literal[
        "parent",
        "marriage",
        "constraint",
        "event",
        "boundary",
        "conflict",
        "interrupted",
        "uncertain",
    ]
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class SemanticVerification(BaseModel):
    candidates: int = 0
    neural_confirmed: int = 0
    rejected: int = 0
    uncertain: int = 0
    technical_recovered: int = 0
    review_calls: int = 0
    review_success: int = 0
    additional_proposed: int = 0
    new_evidence: int = 0
    generation_limit: int = 0
    malformed: int = 0
    unavailable: int = 0
    generation_uncertain: int = 0
    context_limit: int = 0
    review_limit: int = 0
    source_veto: int = 0
    missing_votes: int = 0
    conflicting_votes: int = 0
    reference: int = 0
    shape: int = 0
    invalid_quote: int = 0
    unsupported: int = 0


class SemanticNode(BaseModel):
    generation_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tokenization_seconds: float = 0
    generation_seconds: float = 0
    errors: int = 0


class SemanticProgress(BaseModel):
    verification: SemanticVerification | None = None
    model_nodes: list[SemanticNode] | None = None
    cpu_layout_seconds: float = 0
    engine: Literal["3.3.6", "3.3.8", "4.0", "4.1", "4.2", "4.3"] | None = None
    submitted_chars: int = 0
    v4_submitted_chars: int = 0
    verified_chars: int = 0
    analyzed_chars: int = 0
    unfinished_windows: int = 0
    unconfirmed_claims: int = 0
    needs_review: int = 0
    v4_rejected: int = 0
    restored_tasks: int = 0
    review_items: list[ReviewLocation] = Field(default_factory=list, max_length=64)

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
    semantic_source_version: str | None = None
    semantic_outcome: (
        Literal["processing", "completed", "completed_with_review", "partial", "failed"] | None
    ) = None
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
