"""Additive C-02.3/4 contracts; scores are heuristic, never calibrated probabilities."""

from typing import Literal

from pydantic import Field, computed_field, model_validator

from ..models import Digest, Identifier, Model, ResearcherConfirmation, Text
from .models import (
    ProvenanceRef,
    RelationshipEvidence,
    RelationshipProposal,
    RelationshipResult,
    RelationshipSpec,
    digest,
)

INFERENCE_VERSION = "family-inference-0.2"


class ConfirmedKinship(Model):
    """An externally reviewed source assertion, not a decision made by this algorithm."""

    id: Identifier
    subject_id: Identifier
    object_id: Identifier
    relationship: RelationshipSpec
    source_refs: tuple[ProvenanceRef, ...] = Field(min_length=1)
    confirmation: ResearcherConfirmation
    status: Literal["researcher_confirmed"] = "researcher_confirmed"


class InferenceConfig(Model):
    direct_weight: float = Field(default=65, ge=0, le=100, allow_inf_nan=False)
    shared_parent_weight: float = Field(default=70, ge=0, le=100, allow_inf_nan=False)
    indirect_weight: float = Field(default=30, ge=0, le=100, allow_inf_nan=False)
    surname_weight: float = Field(default=2, ge=0, le=100, allow_inf_nan=False)
    temporal_weight: float = Field(default=6, ge=0, le=100, allow_inf_nan=False)
    context_weight: float = Field(default=3, ge=0, le=100, allow_inf_nan=False)
    conflict_penalty: float = Field(default=25, ge=0, le=100, allow_inf_nan=False)
    high_threshold: float = Field(default=80, ge=0, le=100)
    medium_threshold: float = Field(default=60, ge=0, le=100)
    low_threshold: float = Field(default=35, ge=0, le=100)
    publication_threshold: float = Field(default=35, ge=0, le=100)
    min_parent_age: int = Field(default=12, ge=0, le=100)
    max_parent_age: int = Field(default=75, ge=1, le=150)
    approximate_years: int = Field(default=5, ge=0, le=100)
    posthumous_years: int = Field(default=1, ge=0, le=5)
    max_participants: int = Field(default=1000, ge=1)
    max_hypotheses: int = Field(default=5000, ge=1)
    max_evidence: int = Field(default=15000, ge=1)
    max_context_bytes: int = Field(default=4_000_000, ge=1)
    time_budget_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)
    place_aliases: tuple[tuple[Text, Text], ...] = ()

    @model_validator(mode="after")
    def ordered(self):
        if not self.low_threshold <= self.medium_threshold <= self.high_threshold:
            raise ValueError("Confidence thresholds must be ordered")
        if self.min_parent_age > self.max_parent_age:
            raise ValueError("Reversed parental age heuristics")
        return self


class ExplanationFactor(Model):
    code: Text
    description: Text
    weight: float = Field(allow_inf_nan=False)
    values: dict = Field(default_factory=dict)
    source_refs: tuple[ProvenanceRef, ...] = ()
    fact_status: Literal["proposed", "researcher_confirmed", "derived", "missing"]
    dependency_ids: tuple[Identifier, ...] = ()


class FamilyConflict(Model):
    code: Text
    description: Text
    proposal_ids: tuple[Identifier, ...]
    severity: Literal["warning", "conflict"] = "warning"


class ScoredRelationship(RelationshipProposal):
    scoring_method: Literal["additive-heuristic"] = "additive-heuristic"
    factors: tuple[ExplanationFactor, ...]
    missing_information: tuple[Text, ...] = ()
    evidence_types: tuple[Literal["direct", "indirect"], ...]
    dependency_ids: tuple[Identifier, ...] = ()
    config_sha256: Digest
    low_threshold: float
    publication_threshold: float
    confidence_level: Literal["high", "medium", "low", "very_low"]
    sibling_basis: Literal["unknown", "shared_parent", "full", "half"] = "unknown"
    shared_parent_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def computed_input(cls, value):
        if isinstance(value, dict):
            value = {
                k: v for k, v in value.items() if k not in {"is_low_confidence", "is_publishable"}
            }
        return value

    @computed_field
    @property
    def is_low_confidence(self) -> bool:
        return self.confidence_percent < self.low_threshold

    @computed_field
    @property
    def is_publishable(self) -> bool:
        # Contradictions stay reviewable, even with custom weights/thresholds.
        blocked = any(
            f.code.endswith("_CONFLICT")
            or f.code
            in {
                "PARENT_CYCLE",
                "ALTERNATIVE_PARENTS",
                "SELF_RELATIONSHIP",
                "SOURCE_CONTRADICTION",
                "SOURCE_DENIAL",
                "ADOPTION_UNCERTAIN",
            }
            for f in self.factors
        )
        return self.confidence_percent >= self.publication_threshold and not blocked


class InferenceResult(Model):
    schema_version: Literal["c-02.3"] = "c-02.3"
    algorithm_version: str = INFERENCE_VERSION
    inference_method: Literal["bounded-one-pass"] = "bounded-one-pass"
    context_sha256: Digest
    config: InferenceConfig
    config_sha256: Digest
    evidence: tuple[RelationshipEvidence, ...] = ()
    proposals: tuple[ScoredRelationship, ...] = ()
    unresolved: tuple[RelationshipEvidence, ...] = ()
    conflicts: tuple[FamilyConflict, ...] = ()
    truncated: bool = False
    truncation_reasons: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def consistent(self):
        RelationshipResult(
            context_sha256=self.context_sha256,
            evidence=self.evidence,
            proposals=self.proposals,
            unresolved=self.unresolved,
        )
        if self.config_sha256 != digest(self.config.model_dump(mode="json")):
            raise ValueError("Configuration digest differs")
        for p in self.proposals:
            if p.config_sha256 != self.config_sha256:
                raise ValueError("Proposal configuration differs")
            expected = round(max(0, min(100, sum(f.weight for f in p.factors))), 2)
            if p.confidence_percent != expected or len({f.code for f in p.factors}) != len(
                p.factors
            ):
                raise ValueError("Score differs from unique explanation factors")
        if self.truncated != bool(self.truncation_reasons):
            raise ValueError("Truncation must be explained")
        if any(p.status != "proposed" or p.origin != "automatic" for p in self.proposals):
            raise ValueError("Inference cannot review relationships")
        return self
