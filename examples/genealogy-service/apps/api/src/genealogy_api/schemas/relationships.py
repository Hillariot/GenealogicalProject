"""Mention-based relationships; request bodies cannot assert researcher identity."""

from typing import Annotated, Literal

from genealogy_matching.relationships import RelationshipSpec
from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[
    str, Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
]
RequestId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class InferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: Identifier | None = None
    mention_ids: list[Identifier] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def scope(self):
        if (self.document_id is None) == (not self.mention_ids):
            raise ValueError("Choose one bounded document or mention scope")
        if len(set(self.mention_ids)) != len(self.mention_ids):
            raise ValueError("Duplicate mention IDs")
        return self


class RelationDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision_id: Identifier
    expected_decision_version: int = Field(ge=0)
    request_id: RequestId
    action: Literal["confirm", "reject"]
    reason: str | None = Field(default=None, max_length=4000)


class ManualRelationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: RequestId
    subject_mention_id: Identifier
    object_mention_id: Identifier
    relationship: RelationshipSpec
    assertion: str = Field(min_length=1, max_length=4000)
    comment: str | None = Field(default=None, max_length=4000)
    # Optional source is selected from verified immutable extraction provenance.
    source_page_id: Identifier | None = None

    @model_validator(mode="after")
    def distinct(self):
        if self.relationship.event_id and len(self.relationship.event_id) > 200:
            raise ValueError("Marriage event ID exceeds the identifier budget")
        if any(
            len(value) > 4000
            for value in self.relationship.date.model_dump().values()
            if isinstance(value, str)
        ):
            raise ValueError("Historical date exceeds the text budget")
        if not self.assertion.strip():
            raise ValueError("Manual assertion must not be blank")
        if self.subject_mention_id == self.object_mention_id:
            raise ValueError("A relation requires distinct mentions")
        return self


class RelationRead(BaseModel):
    id: str
    endpoint_kind: Literal["mention"]
    source_endpoint: str
    target_endpoint: str
    type: Literal["parent", "adoptive_parent", "spouse", "sibling"]
    direction: Literal["parent_to_child", "adoptive_parent_to_child", "symmetric"]
    origin: Literal["automatic", "manual"]
    author_id: str | None
    status: Literal["proposed", "confirmed", "rejected"]
    decision_version: int
    revision_id: str
    revision: int
    reviewed_revision_id: str | None
    relationship: RelationshipSpec
    reviewed_relationship: RelationshipSpec | None
    reviewed_evidence_current: bool | None
    reviewed_source_refs: list[dict]
    adoption_basis: Literal["unspecified", "explicit_adoption", "foster_term"]
    confidence_percent: float | None
    current: bool
    evidence_current: bool
    freshness: Literal["current", "stale"]
    source_refs: list[dict]
    evidence: list[dict]
    result: dict
    input_versions: dict
    input_fingerprint: str
    context_sha256: str
    config_version: str
    marriage_event: str | None
    parentage: Literal["unknown", "biological"]
    history_url: str


class GraphRelation(BaseModel):
    """Fields consumed by the tree, excluding the repeated run manifest."""

    id: str
    source_endpoint: str
    target_endpoint: str
    type: Literal["parent", "adoptive_parent", "spouse", "sibling"]
    direction: Literal["parent_to_child", "adoptive_parent_to_child", "symmetric"]
    status: Literal["proposed", "confirmed", "rejected"]
    decision_version: int
    revision_id: str
    reviewed_evidence_current: bool | None
    confidence_percent: float | None
    freshness: Literal["current", "stale"]
    source_refs: list[dict]
    evidence: list[dict]
    result: dict


class GraphList(BaseModel):
    items: list[GraphRelation]
    publication_threshold: float
    total: int
    limit: int
    offset: int


class RelationList(BaseModel):
    items: list[RelationRead]
    publication_threshold: float
    total: int
    limit: int
    offset: int


class InferenceRead(BaseModel):
    run_id: str
    run_ids: list[str] | None = None
    relationship_ids: list[str]
    fingerprint: str
    context_sha256: str
    truncated: Literal[False]
    next_stage: Literal["genealogy_tree_pending"]


class DecisionRead(BaseModel):
    id: str
    decision_id: str
    revision_id: str
    decision_version: int
    status: Literal["confirmed", "rejected"]


class RelationHistory(BaseModel):
    revisions: list[dict]
    decisions: list[dict]
    revision_total: int
    decision_total: int
    limit: int
    offset: int
