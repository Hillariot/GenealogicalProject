"""C-owned, read-only graph contracts; no registry or persistence claims."""

from typing import Literal, Protocol

from pydantic import Field, model_validator

from ..models import Digest, Identifier, MatchingDataset, MentionFacts, Model
from ..relationships.models import ProvenanceRef, RelationshipSpec, ReviewStatus

VERSION = "genealogy-graph-0.2"


class IdentityDecision(Model):
    proposal_id: Identifier
    revision_id: Identifier
    decision_id: Identifier
    left: Identifier
    right: Identifier
    status: Literal["confirmed", "rejected"]
    current: bool
    input_fingerprints: tuple[Digest, ...]
    source_record: dict = Field(default_factory=dict)


class GraphRelation(Model):
    """One effective C-02 revision. Reviewed semantics are selected by the adapter."""

    relation_id: Identifier
    revision_id: Identifier
    reviewed_revision_id: Identifier | None = None
    subject_id: Identifier
    object_id: Identifier
    relationship: RelationshipSpec
    status: ReviewStatus = "proposed"
    confidence_percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    origin: Literal["automatic", "manual"] = "automatic"
    current: bool
    source_refs: tuple[ProvenanceRef, ...] = Field(min_length=1)
    evidence: tuple[dict, ...] = ()
    conflicts: tuple[str, ...] = ()


class GraphConfig(Model):
    publication_threshold: float = Field(default=35, ge=0, le=100, allow_inf_nan=False)


class GraphInput(Model):
    """Authorized complete source snapshot supplied by a trusted reader.

    Local IDs are not authentication. Providers must authenticate decisions, select
    their effective revision and read sources/freshness in one consistent snapshot.
    """

    datasets: tuple[MatchingDataset, ...]
    identities: tuple[IdentityDecision, ...] = ()
    relations: tuple[GraphRelation, ...] = ()
    evidence: tuple[dict, ...] = ()
    diagnostics: tuple[str, ...] = ()
    source_revision: str


class GraphDataProvider(Protocol):
    def snapshot(self) -> GraphInput: ...


class GraphNode(Model):
    key: Identifier
    identity_kind: Literal["confirmed_person", "confirmed_mention_group", "unresolved_mention"]
    mention_ids: tuple[Identifier, ...]
    person_id: Identifier | None = None
    records: tuple[MentionFacts, ...]
    identity_decision_ids: tuple[Identifier, ...] = ()
    uncertain: bool
    current: bool


class GraphEdge(Model):
    key: Identifier
    source: Identifier
    target: Identifier
    direction: Literal["parent_to_child", "adoptive_parent_to_child", "symmetric"]
    relationship: RelationshipSpec
    assertions: tuple[GraphRelation, ...]
    conflicts: tuple[str, ...] = ()


class GraphSnapshot(Model):
    schema_version: Literal["c-04.1"] = "c-04.1"
    algorithm_version: str = VERSION
    snapshot_id: Digest
    input_fingerprint: Digest
    source_revision: str
    config: GraphConfig
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    sources: tuple[MatchingDataset, ...]
    identities: tuple[IdentityDecision, ...]
    evidence: tuple[dict, ...]
    diagnostics: tuple[str, ...]
    current: bool
    previous_snapshot_id: Digest | None = None
    update_basis: Digest | None = None
    input_current_flags: tuple[tuple[Identifier, bool], ...] = ()

    @model_validator(mode="after")
    def references(self):
        keys = {n.key for n in self.nodes}
        if len(keys) != len(self.nodes) or len({e.key for e in self.edges}) != len(self.edges):
            raise ValueError("Duplicate graph key")
        if any(e.source not in keys or e.target not in keys for e in self.edges):
            raise ValueError("Unknown graph endpoint")
        return self

    def projection(
        self, *, audit: bool = False, include_stale: bool = False, include_weak: bool = False
    ) -> tuple[GraphEdge, ...]:
        """Filter assertions before grouping; rejected facts only appear in audit."""
        if audit:
            return self.edges
        edges = []
        for edge in self.edges:
            assertions = tuple(
                a
                for a in edge.assertions
                if a.status != "rejected"
                and (a.current or include_stale)
                and (
                    a.status == "confirmed"
                    or a.origin == "manual"
                    or include_weak
                    or all(
                        record.get("c02_proposal", {}).get("is_publishable", True)
                        for record in a.evidence
                    )
                )
                and (
                    a.status == "confirmed"
                    or include_weak
                    or a.confidence_percent is not None
                    and a.confidence_percent >= self.config.publication_threshold
                )
            )
            if assertions:
                edges.append(edge.model_copy(update={"assertions": assertions}))
        return tuple(edges)

    def connections(self, key: str, **projection) -> tuple[GraphEdge, ...]:
        if key not in {n.key for n in self.nodes}:
            raise KeyError(key)
        return tuple(e for e in self.projection(**projection) if key in (e.source, e.target))
