"""C-owned contracts. No persistence, identity merging or automatic review."""

import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from ..models import Digest, HistoricalDate, Identifier, Model, Text

ALGORITHM_VERSION = "direct-relationships-0.1"
RelationshipKind = Literal["parent", "adoptive_parent", "spouse", "sibling"]
ReviewStatus = Literal["proposed", "confirmed", "rejected"]


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class Participant(Model):
    """Current endpoints retain an occurrence ID, even with external confirmation."""

    kind: Literal["mention", "confirmed_identity", "person", "unresolved"] = "unresolved"
    mention_id: Identifier | None = None
    identity_id: Identifier | None = None
    person_id: Identifier | None = None
    label: str | None = None
    unresolved_reason: Text | None = None
    sex: Literal["male", "female", "unknown"] = "unknown"
    sex_basis_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def references(self):
        if self.kind == "unresolved":
            if self.identity_id or self.person_id or not self.unresolved_reason:
                raise ValueError("Unresolved participant needs a reason and no identity claims")
        elif self.unresolved_reason:
            raise ValueError("Resolved participant cannot have an unresolved reason")
        elif self.kind == "mention":
            if not self.mention_id or self.identity_id or self.person_id:
                raise ValueError("A mention does not prove a person identity")
        elif self.kind == "confirmed_identity":
            if not all((self.mention_id, self.identity_id, self.person_id)):
                raise ValueError("External confirmation requires all identity references")
        elif not self.person_id or self.mention_id or self.identity_id:
            raise ValueError("Person endpoint requires a registry ID")
        if self.sex != "unknown" and not self.sex_basis_ids:
            raise ValueError("Sex requires explicit contextual or fact evidence")
        return self

    @property
    def key(self) -> str:
        # A confirmed match/group never physically replaces an occurrence.
        return self.mention_id or self.person_id or "unresolved"


class RelationshipSpec(Model):
    kind: RelationshipKind
    parentage: Literal["unknown", "biological"] = "unknown"
    adoption_basis: Literal["unspecified", "explicit_adoption", "foster_term"] = "unspecified"
    marital_status: Literal["unspecified", "current", "former", "historical"] = "unspecified"
    event_id: Identifier | None = None
    date: HistoricalDate = Field(default_factory=HistoricalDate)

    @model_validator(mode="after")
    def qualifiers(self):
        if self.kind != "parent" and self.parentage != "unknown":
            raise ValueError("Biological parentage only applies to parent relationships")
        if self.kind != "adoptive_parent" and self.adoption_basis != "unspecified":
            raise ValueError("Adoption qualifier on another relationship")
        if self.kind != "spouse" and (
            self.marital_status != "unspecified"
            or self.event_id is not None
            or self.date.precision != "unknown"
        ):
            raise ValueError("Marriage event qualifiers on another relationship")
        return self


class ProvenanceRef(Model):
    source_id: Identifier
    document_id: Identifier
    page_id: Identifier
    input_version_id: Identifier
    text_sha256: Digest
    extraction_version_id: Identifier | None = None
    artifact_sha256: Digest | None = None
    source_snapshot_sha256: Digest | None = None
    archive_description: dict | None = None
    source_url: str | None = None
    mention_ids: tuple[Identifier, ...] = ()
    fact_ids: tuple[Identifier, ...] = ()
    quote: str | None = None
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def coordinates(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("Both character boundaries are required")
        if self.start is not None and (self.start >= self.end or self.quote is None):
            raise ValueError("A span requires a nonempty interval and a quote")
        if self.artifact_sha256 and not self.extraction_version_id:
            raise ValueError("Artifact checksum needs an extraction version")
        return self


class RelationshipEvidence(Model):
    id: Identifier
    evidence_type: Literal["direct", "indirect"] = "direct"
    context_sha256: Digest
    subject: Participant
    object: Participant
    relationship: RelationshipSpec
    source_refs: tuple[ProvenanceRef, ...] = Field(min_length=1)
    original_term: str | None = None
    rule: Text
    algorithm_version: Text = ALGORITHM_VERSION
    uncertain: bool = False
    negated: bool = False
    contradictory: bool = False
    unresolved_reasons: tuple[Text, ...] = ()
    explanations: tuple[Text, ...] = Field(min_length=1)

    @property
    def can_propose(self) -> bool:
        return (
            self.subject.kind != "unresolved"
            and self.object.kind != "unresolved"
            and self.subject.key != self.object.key
            and not self.negated
            and not self.unresolved_reasons
        )


class RelationshipView(Model):
    subject: Participant
    object: Participant
    role: Literal[
        "parent",
        "child",
        "adoptive_parent",
        "adoptive_child",
        "spouse",
        "sibling",
        "brother",
        "sister",
    ]
    direction: Literal["forward", "inverse", "symmetric"]


class RelationshipProposal(Model):
    id: Identifier
    subject: Participant
    object: Participant
    relationship: RelationshipSpec
    direction: Literal["parent_to_child", "adoptive_parent_to_child", "symmetric"]
    confidence_percent: float = Field(ge=0, le=100)
    positives: tuple[Text, ...] = Field(min_length=1)
    negatives: tuple[Text, ...] = ()
    explanations: tuple[Text, ...] = Field(min_length=1)
    source_refs: tuple[ProvenanceRef, ...] = Field(min_length=1)
    evidence_ids: tuple[Identifier, ...] = Field(min_length=1)
    input_version_ids: tuple[Identifier, ...] = Field(min_length=1)
    algorithm_version: Text = ALGORITHM_VERSION
    status: ReviewStatus = "proposed"
    origin: Literal["automatic", "manual"] = "automatic"
    current: bool = True
    context_sha256: Digest

    @model_validator(mode="after")
    def endpoints(self):
        if "unresolved" in {self.subject.kind, self.object.kind}:
            raise ValueError("A proposal needs two resolved endpoints")
        if self.subject.key == self.object.key or (
            self.subject.person_id and self.subject.person_id == self.object.person_id
        ):
            raise ValueError("A relationship cannot join one occurrence to itself")
        expected = {
            "parent": "parent_to_child",
            "adoptive_parent": "adoptive_parent_to_child",
            "spouse": "symmetric",
            "sibling": "symmetric",
        }[self.relationship.kind]
        if self.direction != expected:
            raise ValueError("Direction differs from relationship kind")
        if expected == "symmetric" and self.subject.key > self.object.key:
            raise ValueError("Symmetric endpoints must be canonical")
        return self

    def view(self, *, reverse: bool = False) -> RelationshipView:
        a, b = (self.object, self.subject) if reverse else (self.subject, self.object)
        kind = self.relationship.kind
        if kind == "parent":
            role = "child" if reverse else "parent"
        elif kind == "adoptive_parent":
            role = "adoptive_child" if reverse else "adoptive_parent"
        elif kind == "sibling":
            role = {"male": "brother", "female": "sister"}.get(a.sex, "sibling")
        else:
            role = "spouse"
        return RelationshipView(
            subject=a,
            object=b,
            role=role,
            direction="symmetric"
            if kind in {"spouse", "sibling"}
            else "inverse"
            if reverse
            else "forward",
        )


class RelationshipResult(Model):
    schema_version: Literal["c-02.1"] = "c-02.1"
    algorithm_version: Text = ALGORITHM_VERSION
    context_sha256: Digest
    evidence: tuple[RelationshipEvidence, ...] = ()
    proposals: tuple[RelationshipProposal, ...] = ()
    unresolved: tuple[RelationshipEvidence, ...] = ()
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def consistency(self):
        items = {e.id: e for e in self.evidence}
        if len(items) != len(self.evidence):
            raise ValueError("Duplicate evidence IDs")
        if len({p.id for p in self.proposals}) != len(self.proposals):
            raise ValueError("Duplicate proposal IDs")
        if any(e.context_sha256 != self.context_sha256 for e in self.evidence):
            raise ValueError("Evidence context differs from result")
        if self.unresolved != tuple(e for e in self.evidence if not e.can_propose):
            raise ValueError("Unresolved evidence must match the complete evidence list")
        for proposal in self.proposals:
            if proposal.context_sha256 != self.context_sha256:
                raise ValueError("Proposal context differs from result")
            if not set(proposal.evidence_ids) <= items.keys() or any(
                not items[eid].can_propose for eid in proposal.evidence_ids
            ):
                raise ValueError("Proposal references missing or unresolved evidence")
            refs = [ref for eid in proposal.evidence_ids for ref in items[eid].source_refs]
            if any(ref not in refs for ref in proposal.source_refs):
                raise ValueError("Proposal source differs from its evidence")
            if set(proposal.input_version_ids) != {ref.input_version_id for ref in refs}:
                raise ValueError("Proposal inputs differ from its evidence")
        return self
