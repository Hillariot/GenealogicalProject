"""Immutable graph revision envelopes and Backend handoff, not a second ledger."""

from typing import Literal, Protocol

from pydantic import model_validator

from ..models import Digest, Identifier, Model, Text
from ..relationships import InferenceResult, RelationshipContext
from ..relationships.models import digest
from .builder import dataset_fingerprint
from .models import GraphInput, GraphSnapshot
from .provenance import (
    ProvenanceReader,
    ProvenanceReport,
    StoredReference,
    edge_provenance,
    verify_graph_provenance,
)
from .updates import GraphDifference, GraphUpdate, compare_graphs


class GraphChangeEvent(Model):
    id: Identifier
    kind: Literal[
        "initial",
        "ocr_correction",
        "extraction",
        "structured_correction",
        "match_decision",
        "relation_decision",
        "reanalysis",
    ]
    reason: Text
    source_records: tuple[StoredReference, ...] = ()

    @model_validator(mode="after")
    def source_event(self):
        if self.kind != "initial" and not self.source_records:
            raise ValueError("A change needs references to its actual source event/records")
        return self


class GraphRevision(Model):
    schema_version: Literal["c-04.5"] = "c-04.5"
    revision_id: Digest
    previous_revision_id: Digest | None
    snapshot: GraphSnapshot
    source_checkpoint: Text
    event: GraphChangeEvent
    difference: GraphDifference
    added_active_edges: tuple[str, ...]
    removed_active_edges: tuple[str, ...]
    stale_dependencies: tuple[str, ...]
    source_references: tuple[StoredReference, ...]
    analysis_results: tuple[InferenceResult, ...] = ()
    provenance: ProvenanceReport

    @model_validator(mode="after")
    def seal(self):
        if digest(self.model_dump(mode="json", exclude={"revision_id"})) != self.revision_id:
            raise ValueError("GraphRevision content fingerprint mismatch")
        if self.provenance.snapshot_id != self.snapshot.snapshot_id:
            raise ValueError("Provenance report belongs to another snapshot")
        return self


class SaveGraphRevision(Model):
    revision: GraphRevision
    expected_previous_revision_id: Digest | None
    expected_source_checkpoint: Text
    idempotency_key: Digest


class SaveReceipt(Model):
    revision_id: Digest
    stored: bool
    durable: bool
    storage_reference: str | None


class GraphReadState(Model):
    data: GraphInput
    head_revision_id: Digest | None


class RevisionPage(Model):
    items: tuple[GraphRevision, ...]
    next_cursor: str | None


class GraphHistoryBackend(ProvenanceReader, Protocol):
    """Implement with existing authorized source/C-01/C-02 repositories.

    append must atomically compare BOTH head and source checkpoint, enforce
    content immutability/idempotency, and return a truthful durability receipt.
    No production append implementation or PostgreSQL table is supplied here.
    """

    def current(self) -> GraphReadState: ...
    def revision(self, revision_id: str) -> GraphRevision | None: ...
    def history(self, *, cursor: str | None = None, limit: int = 50) -> RevisionPage: ...
    def append(self, request: SaveGraphRevision) -> SaveReceipt: ...


def _reviews(snapshot):
    return {
        r.relation_id: r
        for edge in snapshot.edges
        for r in edge.assertions
        if r.status != "proposed"
    }


def _check_event_records(reader, event):
    for reference in event.source_records:
        record = reader.record(reference)
        if record is None or record.get("id") != reference.id:
            raise ValueError("Originating event record unavailable")
        actor = record.get(
            "reviewer_id",
            record.get("author_id", record.get("confirmation", {}).get("researcher_id")),
        )
        if (
            reference.actor_id
            and actor != reference.actor_id
            or reference.action
            and record.get("action") != reference.action
            or reference.revision_id
            and record.get("revision_id", record.get("id")) != reference.revision_id
        ):
            raise ValueError("Originating event author/action/revision mismatch")


def create_graph_revision(
    snapshot: GraphSnapshot,
    event: GraphChangeEvent,
    *,
    previous: GraphRevision | None = None,
    reader: ProvenanceReader | None = None,
    analysis_results: tuple[InferenceResult, ...] = (),
    contexts: tuple[RelationshipContext, ...] = (),
) -> GraphRevision:
    snapshot = GraphSnapshot.model_validate(snapshot.model_dump(mode="json"))
    event = GraphChangeEvent.model_validate(event.model_dump(mode="json"))
    if reader:
        _check_event_records(reader, event)
    if previous:
        previous = GraphRevision.model_validate(previous.model_dump(mode="json"))
        if snapshot == previous.snapshot:
            return previous
        if snapshot.previous_snapshot_id not in {None, previous.snapshot.snapshot_id}:
            raise ValueError("Graph snapshot previous-state conflict")
        old_reviews = _reviews(previous.snapshot)
        new_reviews = {r.relation_id: r for edge in snapshot.edges for r in edge.assertions}
        decision_events = {
            (r.entity_id, r.id)
            for r in event.source_records
            if r.kind == "relation_decision" and r.entity_id
        }
        for rid, old in old_reviews.items():
            new = new_reviews.get(rid)
            if new is None:
                raise ValueError("Reviewed history cannot be physically removed")
            if (
                new.status == "confirmed"
                and old.status == "confirmed"
                and old.relationship != new.relationship
                and old.reviewed_revision_id == new.reviewed_revision_id
            ):
                raise ValueError("Reviewed revision semantics are immutable")
            if (
                new.status != old.status
                or new.relationship != old.relationship
                or new.reviewed_revision_id != old.reviewed_revision_id
            ) and not any(
                (rid, d["id"]) in decision_events
                for entry in new.evidence
                if "c02_records" in entry
                for d in entry["c02_records"]["decisions"]
                if d["decision_version"]
                == next(
                    (
                        item["backend_relation_read"]["decision_version"]
                        for item in new.evidence
                        if "backend_relation_read" in item
                    ),
                    None,
                )
            ):
                raise ValueError(
                    "A reviewed change requires an actual researcher decision reference"
                )
    report = verify_graph_provenance(
        snapshot,
        reader=reader,
        analysis_results=analysis_results,
        contexts=contexts,
        historical_sources=previous.snapshot.sources if previous else (),
    )
    if not report.valid:
        raise ValueError(
            "Graph provenance failed: "
            + ", ".join(
                sorted({i.code for i in report.issues if i.severity in {"error", "unavailable"}})
            )
        )
    baseline = (
        previous.snapshot if previous else snapshot.model_copy(update={"nodes": (), "edges": ()})
    )
    difference = compare_graphs(baseline, snapshot)
    old_active = {e.key for e in baseline.projection()}
    new_active = {e.key for e in snapshot.projection()}
    refs = list(event.source_records)
    for decision in snapshot.identities:
        refs.extend(
            [
                StoredReference(
                    system="C-01",
                    kind="match_decision",
                    id=decision.decision_id,
                    entity_id=decision.proposal_id,
                    revision_id=decision.revision_id,
                ),
                StoredReference(
                    system="C-01",
                    kind="match_revision",
                    id=decision.revision_id,
                    entity_id=decision.proposal_id,
                ),
            ]
        )
    stale = set()
    for edge in snapshot.edges:
        trace = edge_provenance(snapshot, edge.key)
        for item in trace.assertions:
            refs.extend(item.references)
            if not item.relation.current:
                stale.add(item.relation.relation_id)
                stale.update(item.dependencies)
    for ds in snapshot.sources:
        for v in ds.inputs:
            refs.append(
                StoredReference(
                    system="artifact",
                    kind="text_version",
                    id=v.id,
                    entity_id=v.document_id,
                    fingerprint=v.sha256,
                )
            )
        if ds.extraction_version_id:
            refs.append(
                StoredReference(
                    system="artifact",
                    kind="extraction",
                    id=ds.extraction_version_id,
                    fingerprint=ds.artifact_sha256,
                )
            )
    unique = {r.model_dump_json(): r for r in refs}
    body = dict(
        schema_version="c-04.5",
        previous_revision_id=previous.revision_id if previous else None,
        snapshot=snapshot.model_dump(mode="json"),
        source_checkpoint=snapshot.source_revision,
        event=event.model_dump(mode="json"),
        difference=difference.model_dump(mode="json"),
        added_active_edges=sorted(new_active - old_active),
        removed_active_edges=sorted(old_active - new_active),
        stale_dependencies=sorted(stale),
        source_references=[unique[k].model_dump(mode="json") for k in sorted(unique)],
        analysis_results=[r.model_dump(mode="json") for r in analysis_results],
        provenance=report.model_dump(mode="json"),
    )
    return GraphRevision(**body, revision_id=digest(body))


def revision_from_update(
    update: GraphUpdate,
    event: GraphChangeEvent,
    *,
    previous: GraphRevision,
    reader: ProvenanceReader | None = None,
    contexts=(),
) -> GraphRevision:
    if previous.snapshot != update.previous:
        raise ValueError("Update previous revision mismatch")
    if not update.applied:
        return GraphRevision.model_validate(previous.model_dump(mode="json"))
    return create_graph_revision(
        update.snapshot,
        event,
        previous=previous,
        reader=reader,
        analysis_results=update.inference_results,
        contexts=contexts,
    )


def request_revision_save(backend: GraphHistoryBackend, revision: GraphRevision) -> SaveReceipt:
    """Prepare a verifiable request; Backend must repeat checks atomically at append."""
    revision = GraphRevision.model_validate(revision.model_dump(mode="json"))
    state = backend.current()
    if state.head_revision_id == revision.revision_id:
        saved = backend.revision(revision.revision_id)
        if saved is None or saved != revision:
            raise ValueError("Stored revision content mismatch")
    elif state.head_revision_id != revision.previous_revision_id:
        raise ValueError("Graph revision head conflict")
    if state.data.source_revision != revision.source_checkpoint:
        raise ValueError("Source checkpoint changed before save")
    if sorted(dataset_fingerprint(ds) for ds in revision.snapshot.sources) != sorted(
        dataset_fingerprint(ds) for ds in state.data.datasets
    ):
        raise ValueError("Current source manifest differs from the saved graph")
    if sorted(d.model_dump_json() for d in revision.snapshot.identities) != sorted(
        d.model_dump_json() for d in state.data.identities
    ):
        raise ValueError("Current identity decisions differ from the saved graph")
    expected_reviews = {
        r.relation_id: r
        for r in state.data.relations
        if r.status != "proposed" or r.origin == "manual"
    }
    graph_reviews = {
        r.relation_id: r
        for edge in revision.snapshot.edges
        for r in edge.assertions
        if r.status != "proposed" or r.origin == "manual"
    }
    names = ("subject_id", "object_id", "relationship", "status", "origin", "reviewed_revision_id")

    def tokens(relation):
        return {
            (dto["id"], dto["decision_version"], dto.get("reviewed_revision_id"))
            for entry in relation.evidence
            if (dto := entry.get("backend_relation_read")) is not None
        }

    if any(
        rid in graph_reviews and tokens(relation) != tokens(graph_reviews[rid])
        for rid, relation in expected_reviews.items()
    ):
        raise ValueError("Current researcher decision versions differ from the saved graph")
    if expected_reviews.keys() != graph_reviews.keys() or any(
        any(getattr(relation, name) != getattr(graph_reviews[rid], name) for name in names)
        for rid, relation in expected_reviews.items()
    ):
        raise ValueError("Current researcher decisions differ from the saved graph")
    report = verify_graph_provenance(
        revision.snapshot, reader=backend, analysis_results=revision.analysis_results
    )
    if not report.valid or report.current is False:
        # Historical stale data is allowed when it was explicitly recorded as stale.
        if not report.valid or revision.snapshot.current:
            raise ValueError("Authoritative provenance/currentness check failed")
    _check_event_records(backend, revision.event)
    request = SaveGraphRevision(
        revision=revision,
        expected_previous_revision_id=revision.previous_revision_id,
        expected_source_checkpoint=revision.source_checkpoint,
        idempotency_key=revision.revision_id,
    )
    receipt = backend.append(request)
    if (
        receipt.revision_id != revision.revision_id
        or receipt.stored
        and not receipt.storage_reference
    ):
        raise ValueError("Invalid save receipt")
    return receipt
