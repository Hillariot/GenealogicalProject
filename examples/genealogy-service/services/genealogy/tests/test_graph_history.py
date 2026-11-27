"""C-04.5 provenance and Backend handoff; the storage below is test-only memory."""

import pytest
from genealogy_matching.graph import (
    GraphChangeEvent,
    GraphInput,
    GraphReadState,
    GraphRevision,
    RevisionPage,
    SaveReceipt,
    SourceRecord,
    StoredReference,
    build_graph,
    create_graph_revision,
    edge_provenance,
    node_provenance,
    plan_update,
    reassess,
    request_revision_save,
    revision_from_update,
    verify_graph_provenance,
)
from test_graph import data, identity, relation
from test_graph_scale import contexts, corrected, reviewed_family, synthetic


def event(kind="initial", id="initial", record="source-event"):
    return GraphChangeEvent(
        id=id,
        kind=kind,
        reason="Synthetic source change",
        source_records=()
        if kind == "initial"
        else (StoredReference(system="artifact", kind="structured_correction", id=record),),
    )


class MemoryBackend:
    """Contract fixture: encoded immutable bytes, CAS and replay, NOT durable storage."""

    def __init__(self, inputs):
        self.inputs = inputs
        self.head = None
        self.blobs = {}
        self.sources = {
            (v.id, ds.extraction_version_id): SourceRecord(
                dataset=ds, current=ds.input_status == "available"
            )
            for ds in inputs.datasets
            for v in ds.inputs
        }
        self.records = {r.revision_id: {"id": r.revision_id} for r in inputs.relations}
        self.race = False

    def checkpoint(self):
        return self.inputs.source_revision

    def current(self):
        return GraphReadState(data=self.inputs, head_revision_id=self.head)

    def source(self, input_version_id, extraction_version_id):
        return self.sources.get((input_version_id, extraction_version_id))

    def record(self, reference):
        return self.records.get(reference.id)

    def revision(self, revision_id):
        return (
            GraphRevision.model_validate_json(self.blobs[revision_id])
            if revision_id in self.blobs
            else None
        )

    def history(self, *, cursor=None, limit=50):
        offset = int(cursor or 0)
        rows = list(self.blobs)
        return RevisionPage(
            items=tuple(self.revision(key) for key in rows[offset : offset + limit]),
            next_cursor=str(offset + limit) if offset + limit < len(rows) else None,
        )

    def append(self, request):
        record = GraphRevision.model_validate(request.revision.model_dump(mode="json"))
        encoded = record.model_dump_json().encode()
        if self.race:
            self.inputs = self.inputs.model_copy(update={"source_revision": "concurrent-change"})
        if request.expected_source_checkpoint != self.inputs.source_revision:
            raise ValueError("Atomic source checkpoint conflict")
        if request.idempotency_key != record.revision_id:
            raise ValueError("Idempotency mismatch")
        if record.revision_id in self.blobs:
            if self.blobs[record.revision_id] != encoded:
                raise ValueError("Immutable record overwrite")
        else:
            if request.expected_previous_revision_id != self.head:
                raise ValueError("Atomic graph head conflict")
            self.blobs[record.revision_id] = encoded
            self.head = record.revision_id
        return SaveReceipt(
            revision_id=record.revision_id,
            stored=True,
            durable=False,
            storage_reference="memory-test:" + record.revision_id,
        )


def input_data():
    ds = data()
    return GraphInput(datasets=(ds,), relations=(relation(ds),), source_revision="checkpoint1")


def test_initial_revision_json_reconstruction_and_fingerprints():
    inputs = input_data()
    graph = build_graph(inputs)
    report = verify_graph_provenance(graph)
    assert report.valid and report.current is None and report.scope == "embedded"
    revision = create_graph_revision(graph, event())
    assert GraphRevision.model_validate_json(revision.model_dump_json()) == revision
    assert revision.difference.added_nodes == tuple(sorted(n.key for n in graph.nodes))
    assert revision.previous_revision_id is None
    assert create_graph_revision(graph, event()).revision_id == revision.revision_id
    assert create_graph_revision(graph, event(id="repeat"), previous=revision) == revision
    assert graph.model_dump_json() == build_graph(inputs).model_dump_json()


@pytest.mark.parametrize("change", ["snapshot_id", "input_fingerprint"])
def test_modified_snapshot_fingerprint_is_detected(change):
    graph = build_graph(input_data())
    tampered = graph.model_copy(update={change: "f" * 64})
    report = verify_graph_provenance(tampered)
    assert not report.valid and any("FINGERPRINT_MISMATCH" in i.code for i in report.issues)
    with pytest.raises(ValueError, match="provenance failed"):
        create_graph_revision(tampered, event())


def test_missing_source_and_source_version_mismatch():
    inputs = input_data()
    graph = build_graph(inputs)
    reader = MemoryBackend(inputs)
    assert verify_graph_provenance(graph, reader=reader).valid
    reader.sources.clear()
    report = verify_graph_provenance(graph, reader=reader)
    assert not report.valid and any(i.code == "MISSING_SOURCE" for i in report.issues)
    assert all("http" not in i.detail for i in report.issues)
    reader = MemoryBackend(inputs)
    raw = inputs.datasets[0].model_dump()
    raw["artifact_sha256"] = "b" * 64
    from genealogy_matching.models import MatchingDataset

    reader.sources[("v1", "e1")] = SourceRecord(
        dataset=MatchingDataset.model_validate(raw), current=True
    )
    assert any(
        i.code == "SOURCE_VERSION_MISMATCH"
        for i in verify_graph_provenance(graph, reader=reader).issues
    )


def test_original_quote_is_not_replaced_by_normalized_name():
    graph = build_graph(input_data())
    node = graph.nodes[0]
    rec = node.records[0]
    altered = rec.mention.model_copy(
        update={
            "source_refs": (
                rec.mention.source_refs[0].model_copy(update={"quote": "normalized ivan"}),
            )
        }
    )
    node = node.model_copy(update={"records": (rec.model_copy(update={"mention": altered}),)})
    forged = graph.model_copy(update={"nodes": (node, *graph.nodes[1:])})
    assert any(i.code == "QUOTE_MISMATCH" for i in verify_graph_provenance(forged).issues)
    assert (
        node_provenance(graph, graph.nodes[0].key).records[0].mention.source_refs[0].quote
        == rec.mention.source_refs[0].quote
    )


def test_stale_reference_history_remains_valid_with_exact_old_source():
    inputs = input_data()
    r = inputs.relations[0].model_copy(update={"current": False})
    graph = build_graph(GraphInput(**{**inputs.model_dump(), "relations": (r,)}))
    report = verify_graph_provenance(graph)
    assert report.valid and any(i.code == "STALE_REFERENCE" for i in report.issues)
    assert create_graph_revision(graph, event()).snapshot.edges


def test_authoritative_freshness_is_independent_of_local_integrity():
    inputs = input_data()
    graph = build_graph(inputs)
    reader = MemoryBackend(inputs)
    reader.sources[("v1", "e1")] = reader.sources[("v1", "e1")].model_copy(
        update={"current": False}
    )
    report = verify_graph_provenance(graph, reader=reader)
    assert report.valid and report.current is False


@pytest.mark.parametrize("status,expected", [("confirmed", 3), ("rejected", 4)])
def test_match_decisions_multiple_documents_and_alternative_values(status, expected):
    ds = data()
    decision = identity(ds, status=status)
    graph = build_graph(
        GraphInput(datasets=(ds,), identities=(decision,), source_revision="matches")
    )
    assert len(graph.nodes) == expected
    records = [node_provenance(graph, n.key) for n in graph.nodes]
    assert {m for trace in records for m in trace.mention_ids} == {"a", "b", "c", "d"}
    assert any(any(r.kind == "match_decision" for r in trace.decisions) for trace in records)
    assert all(trace.person_id is None for trace in records)


def test_one_person_across_documents_preserves_different_names():
    from genealogy_matching.graph import IdentityDecision, dataset_fingerprint
    from genealogy_matching.models import MatchingDataset

    first = synthetic(2, prefix="a")
    second = synthetic(2, prefix="b")
    from genealogy_matching.models import NameVariant

    raw = second.datasets[0].model_dump()
    v = second.datasets[0].inputs[0]
    text = v.text.replace("Человек", "Человекъ")
    import hashlib

    raw["inputs"] = (
        v.model_copy(update={"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}),
    )
    raw["mentions"] = tuple(
        m.model_copy(
            update={
                "original_text": m.original_text.replace("Человек", "Человекъ"),
                "name": m.name.model_copy(
                    update={
                        "value": m.name.value.replace("Человек", "Человекъ"),
                        "original": m.name.original.replace("Человек", "Человекъ"),
                    }
                ),
                "source_refs": tuple(
                    r.model_copy(update={"quote": r.quote.replace("Человек", "Человекъ")})
                    for r in m.source_refs
                ),
            }
        )
        for m in second.datasets[0].mentions
    )
    changed = MatchingDataset.model_validate(raw)
    variants = tuple(
        m.model_copy(
            update={
                "alternative_names": (
                    NameVariant(
                        original="Человекъ",
                        kind="spelling",
                        basis="source spelling",
                        source_refs=m.source_refs,
                    ),
                )
            }
        )
        for m in changed.mentions
    )
    second = second.model_copy(
        update={
            "datasets": (
                MatchingDataset.model_validate({**changed.model_dump(), "mentions": variants}),
            )
        }
    )
    sources = tuple(
        MatchingDataset.model_validate({**item.datasets[0].model_dump(), "identities": ()})
        for item in (first, second)
    )
    decision = IdentityDecision(
        proposal_id="match",
        revision_id="mv",
        decision_id="md",
        left="a-m0",
        right="b-m0",
        status="confirmed",
        current=True,
        input_fingerprints=tuple(dataset_fingerprint(ds) for ds in sources),
    )
    graph = build_graph(
        GraphInput(datasets=sources, identities=(decision,), source_revision="two-documents")
    )
    node = next(n for n in graph.nodes if len(n.mention_ids) == 2)
    trace = node_provenance(graph, node.key)
    assert len(trace.sources) == 2
    assert {v.document_id for ds in trace.sources for v in ds.inputs} == {"a-doc", "b-doc"}
    assert len(trace.records) == 2
    assert len({record.mention.original_text for record in trace.records}) == 2
    assert any(record.mention.alternative_names for record in trace.records)


def test_derived_sibling_keeps_parent_chain_and_real_c02_replay():
    inputs, links = reviewed_family()
    graph = build_graph(inputs)
    sibling = next(e for e in graph.edges if e.relationship.kind == "sibling")
    trace = edge_provenance(graph, sibling.key)
    assert trace.assertions[0].evidence_type == "derived"
    assert {"parent1", "parent2"} <= set(trace.dependency_chain)
    assert trace.assertions[0].algorithm_versions
    assert trace.assertions[0].configuration_versions
    from genealogy_matching.relationships import build_context, infer_relationships

    context = build_context(inputs.datasets[0], confirmed_links=links)
    result = infer_relationships(context)
    report = verify_graph_provenance(graph, analysis_results=(result,), contexts=(context,))
    assert report.valid and report.replay_verified
    create_graph_revision(graph, event(), analysis_results=(result,), contexts=(context,))


@pytest.mark.parametrize("kind", ["age", "name", "ocr", "extraction"])
def test_reanalysis_records_reason_previous_sources_and_removal_from_active(kind):
    initial = synthetic(4)
    oldgraph = build_graph(initial)
    old = create_graph_revision(oldgraph, event())
    latest = corrected(initial, kind)
    plan = plan_update(oldgraph, latest)
    ctx = contexts(latest, plan)
    update = reassess(oldgraph, latest, ctx)
    revision = revision_from_update(
        update, event("structured_correction", kind), previous=old, contexts=ctx
    )
    assert revision.previous_revision_id == old.revision_id
    assert revision.snapshot.previous_snapshot_id == oldgraph.snapshot_id
    assert revision.stale_dependencies
    assert revision.removed_active_edges
    assert old.snapshot == oldgraph
    assert GraphRevision.model_validate_json(revision.model_dump_json()) == revision


@pytest.mark.parametrize("kind", ["spouse", "adoptive_parent"])
def test_event_qualifiers_and_adoption_source_provenance(kind):
    ds = data()
    r = (
        relation(ds, kind=kind, event_id="marriage-1")
        if kind == "spouse"
        else relation(ds, kind=kind, adoption_basis="explicit_adoption")
    )
    rels = (
        (
            r,
            r.model_copy(
                update={
                    "relation_id": "marriage-2",
                    "relationship": r.relationship.model_copy(update={"event_id": "marriage-2"}),
                }
            ),
        )
        if kind == "spouse"
        else (r,)
    )
    graph = build_graph(GraphInput(datasets=(ds,), relations=rels, source_revision="events"))
    assert len(graph.edges) == (2 if kind == "spouse" else 1)
    for edge in graph.edges:
        trace = edge_provenance(graph, edge.key)
        assert trace.assertions[0].relation.source_refs[0].quote == ds.inputs[0].text
        assert trace.direction == ("symmetric" if kind == "spouse" else "adoptive_parent_to_child")
    assert create_graph_revision(graph, event()).provenance.valid


def test_conflicts_preserved_without_deleting_source_records():
    ds = data()
    rels = (relation(ds), relation(ds, a="c", b="a", rid="reverse"))
    graph = build_graph(GraphInput(datasets=(ds,), relations=rels, source_revision="contradiction"))
    assert any("PARENT_CYCLE" in i for i in graph.diagnostics)
    revision = create_graph_revision(graph, event())
    assert revision.provenance.valid and len(revision.snapshot.edges) == 2


def test_save_contract_idempotence_immutability_and_truthful_durability():
    inputs = input_data()
    r = inputs.relations[0].model_copy(update={"evidence": ({"note": {"value": "original"}},)})
    inputs = inputs.model_copy(update={"relations": (r,)})
    backend = MemoryBackend(inputs)
    revision = create_graph_revision(build_graph(inputs), event())
    receipt = request_revision_save(backend, revision)
    assert receipt.stored and not receipt.durable
    assert request_revision_save(backend, revision) == receipt
    assert len(backend.history().items) == 1
    loaded = backend.revision(revision.revision_id)
    loaded.snapshot.edges[0].assertions[0].evidence[0]["note"]["value"] = "tampered"
    with pytest.raises(ValueError, match="fingerprint"):
        GraphRevision.model_validate(loaded.model_dump())
    corrupted = revision.model_copy(update={"source_checkpoint": "changed"})
    with pytest.raises(ValueError, match="fingerprint"):
        request_revision_save(backend, corrupted)
    assert backend.revision(revision.revision_id) == revision
    assert backend.blobs[revision.revision_id] == revision.model_dump_json().encode()


def test_atomic_checkpoint_race_and_head_conflict_are_rejected():
    inputs = input_data()
    backend = MemoryBackend(inputs)
    revision = create_graph_revision(build_graph(inputs), event())
    backend.race = True
    with pytest.raises(ValueError, match="Atomic source"):
        request_revision_save(backend, revision)
    assert not backend.blobs
    backend = MemoryBackend(inputs)
    backend.head = "f" * 64
    with pytest.raises(ValueError, match="head conflict"):
        request_revision_save(backend, revision)


def test_reviewed_semantics_cannot_be_transferred_to_new_unchecked_hypothesis():
    inputs, links = reviewed_family()
    previous = create_graph_revision(build_graph(inputs), event())
    relations = tuple(
        r.model_copy(update={"status": "proposed"}) if r.relation_id == "parent1" else r
        for r in inputs.relations
    )
    changed = build_graph(GraphInput(**{**inputs.model_dump(), "relations": relations}))
    with pytest.raises(ValueError, match="researcher decision"):
        create_graph_revision(changed, event("reanalysis", "reanalysis"), previous=previous)


def test_researcher_action_mismatch_is_detected():
    ds = data()
    decision = identity(ds)
    inputs = GraphInput(datasets=(ds,), identities=(decision,), source_revision="match")
    graph = build_graph(inputs)
    backend = MemoryBackend(inputs)
    backend.records[decision.decision_id] = {
        "id": decision.decision_id,
        "revision_id": decision.revision_id,
        "action": "reject",
    }
    backend.records[decision.revision_id] = {"id": decision.revision_id}
    report = verify_graph_provenance(graph, reader=backend)
    assert not report.valid and any(i.code == "RECORD_MISMATCH" for i in report.issues)


def test_archive_metadata_mismatch_is_reported_without_replacing_it():
    inputs = input_data()
    r = inputs.relations[0]
    r = r.model_copy(
        update={
            "source_refs": (
                r.source_refs[0].model_copy(update={"archive_description": {"fond": "wrong"}}),
            )
        }
    )
    graph = build_graph(inputs.model_copy(update={"relations": (r,)}))
    assert any(i.code == "SOURCE_METADATA_MISMATCH" for i in verify_graph_provenance(graph).issues)


def test_recomputed_graph_hash_does_not_hide_a_changed_c02_confidence():
    inputs, links = reviewed_family()
    relations = tuple(
        r.model_copy(update={"confidence_percent": 99}) if r.relationship.kind == "sibling" else r
        for r in inputs.relations
    )
    graph = build_graph(inputs.model_copy(update={"relations": relations}))
    report = verify_graph_provenance(graph)
    assert not report.valid and any(i.code == "ASSERTION_RECORD_MISMATCH" for i in report.issues)


def test_external_confirmation_is_never_a_fabricated_backend_revision():
    inputs, _ = reviewed_family()
    graph = build_graph(inputs)
    parent = next(edge for edge in graph.edges if edge.relationship.kind == "parent")
    refs = edge_provenance(graph, parent.key).assertions[0].references
    assert any(ref.kind == "external_confirmation" for ref in refs)
    assert not any(ref.kind in {"relation_revision", "relation_decision"} for ref in refs)


def test_advanced_decision_checkpoint_keeps_history_valid_but_not_current():
    inputs = input_data()
    graph = build_graph(inputs)
    backend = MemoryBackend(inputs)
    backend.inputs = inputs.model_copy(update={"source_revision": "later-decision"})
    report = verify_graph_provenance(graph, reader=backend)
    assert report.valid and report.current is False
    assert any(issue.code == "STALE_CHECKPOINT" for issue in report.issues)


def test_extra_original_input_flag_cannot_escape_the_fingerprint_contract():
    graph = build_graph(input_data())
    graph = graph.model_copy(
        update={"input_current_flags": (*graph.input_current_flags, ("unknown", True))}
    )
    assert any(
        issue.code == "INPUT_MANIFEST_MISMATCH" for issue in verify_graph_provenance(graph).issues
    )


def test_absent_historical_ocr_is_detected_even_with_embedded_previous_sources():
    initial = synthetic(4)
    previous = build_graph(initial)
    latest = corrected(initial, "ocr")
    plan = plan_update(previous, latest)
    update = reassess(previous, latest, contexts(latest, plan))
    backend = MemoryBackend(latest)
    report = verify_graph_provenance(
        update.snapshot,
        reader=backend,
        historical_sources=previous.sources,
        analysis_results=update.inference_results,
    )
    assert not report.valid and any(issue.code == "MISSING_SOURCE" for issue in report.issues)


def test_test_adapter_saves_two_revisions_with_stable_history_pagination():
    initial = synthetic(4)
    backend = MemoryBackend(initial)
    previous = create_graph_revision(build_graph(initial), event())
    request_revision_save(backend, previous)
    old_bytes = backend.blobs[previous.revision_id]
    latest = corrected(initial, "age")
    plan = plan_update(previous.snapshot, latest)
    ctx = contexts(latest, plan)
    update = reassess(previous.snapshot, latest, ctx)
    backend.inputs = latest
    backend.sources = {
        (v.id, ds.extraction_version_id): SourceRecord(dataset=ds, current=True)
        for ds in latest.datasets
        for v in ds.inputs
    }
    backend.records["correction-1"] = {"id": "correction-1"}
    revision = revision_from_update(
        update,
        event("structured_correction", "correction-1", "correction-1"),
        previous=previous,
        reader=backend,
        contexts=ctx,
    )
    receipt = request_revision_save(backend, revision)
    assert receipt.stored and not receipt.durable
    first = backend.history(limit=1)
    second = backend.history(cursor=first.next_cursor, limit=1)
    assert (
        first.items[0].revision_id == previous.revision_id
        and second.items[0].revision_id == revision.revision_id
    )
    assert second.next_cursor is None
    assert backend.blobs[previous.revision_id] == old_bytes
    assert backend.revision(previous.revision_id).snapshot.sources[0].facts[0].value.value == "30"


def test_contradictory_source_values_remain_visible_in_node_trace():
    import hashlib

    from genealogy_matching.models import Fact, MatchingDataset, UncertainValue

    ds = data()
    v = ds.inputs[0]
    text = v.text + " Родился 1860 или 1861."
    raw = ds.model_dump()
    raw["inputs"] = (
        v.model_copy(update={"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}),
    )
    base = ds.mentions[0].source_refs[0]
    first = Fact(
        id="birth-1",
        subject_id="a",
        predicate="birth_date",
        value=UncertainValue(value="1860", precision="exact"),
        source_refs=(base.model_copy(update={"quote": "1860"}),),
        basis="source1",
        depends_on_ids=("a", "v1"),
        contradicts_ids=("birth-2",),
    )
    second = first.model_copy(
        update={
            "id": "birth-2",
            "value": UncertainValue(value="1861", precision="exact"),
            "source_refs": (base.model_copy(update={"quote": "1861"}),),
            "contradicts_ids": ("birth-1",),
        }
    )
    raw["facts"] = (first, second)
    graph = build_graph(
        GraphInput(
            datasets=(MatchingDataset.model_validate(raw),), source_revision="conflicting-values"
        )
    )
    trace = node_provenance(graph, "mention:a")
    assert {fact.value.value for fact in trace.records[0].facts} == {"1860", "1861"}
    assert all(fact.contradicts_ids for fact in trace.records[0].facts)
    assert create_graph_revision(graph, event()).provenance.valid


def test_save_rejects_a_mismatched_current_researcher_manifest():
    inputs = input_data()
    revision = create_graph_revision(build_graph(inputs), event())
    backend = MemoryBackend(inputs)
    backend.inputs = inputs.model_copy(
        update={"relations": (inputs.relations[0].model_copy(update={"status": "confirmed"}),)}
    )
    with pytest.raises(ValueError, match="Current researcher decisions"):
        request_revision_save(backend, revision)
    assert not backend.blobs


def test_originating_event_author_is_checked_without_inventing_an_identity():
    inputs = input_data()
    backend = MemoryBackend(inputs)
    backend.records["existing-event"] = {"id": "existing-event", "reviewer_id": "real-author"}
    proof = StoredReference(
        system="C-02", kind="relation_decision", id="existing-event", actor_id="wrong-author"
    )
    source_event = GraphChangeEvent(
        id="existing-event",
        kind="relation_decision",
        reason="Recorded event",
        source_records=(proof,),
    )
    revision = create_graph_revision(build_graph(inputs), source_event)
    with pytest.raises(ValueError, match="event author"):
        request_revision_save(backend, revision)
    with pytest.raises(ValueError, match="event author"):
        create_graph_revision(build_graph(inputs), source_event, reader=backend)


def test_global_current_flag_cannot_be_changed_independently_of_sources():
    graph = build_graph(input_data())
    forged = graph.model_copy(update={"current": False})
    assert any(
        issue.code == "PROJECTION_MISMATCH" for issue in verify_graph_provenance(forged).issues
    )


def test_reviewed_direct_basis_is_not_replaced_by_new_indirect_evidence():
    from genealogy_matching.graph import from_relation_history
    from genealogy_matching.relationships import RelationshipSpec
    from test_graph import ref

    ds = data()
    spec = RelationshipSpec(kind="parent").model_dump(mode="json")
    old = {
        "relationship": spec,
        "algorithm_version": "reviewed-algorithm",
        "evidence_types": ["direct"],
        "dependency_ids": ["a", "c"],
        "positives": ["reviewed source"],
        "negatives": ["old caution"],
    }
    new = {
        "relationship": spec,
        "algorithm_version": "new-algorithm",
        "evidence_types": ["indirect"],
        "dependency_ids": ["unreviewed-parent"],
        "positives": ["unreviewed new basis"],
        "negatives": [],
    }
    dto = {
        "id": "r",
        "revision_id": "new",
        "reviewed_revision_id": "old",
        "source_endpoint": "a",
        "target_endpoint": "c",
        "status": "confirmed",
        "origin": "automatic",
        "relationship": spec,
        "reviewed_relationship": spec,
        "reviewed_evidence_current": True,
        "evidence_current": True,
        "reviewed_source_refs": [ref(ds).model_dump()],
        "source_refs": [ref(ds).model_dump()],
        "confidence_percent": 99,
        "decision_version": 1,
        "config_version": "new-config",
        "result": new,
        "evidence": [{"evidence_type": "indirect"}],
    }
    history = {
        "offset": 0,
        "revision_total": 2,
        "decision_total": 1,
        "revisions": [
            {"id": "old", "result": old, "config_version": "old-config"},
            {"id": "new", "result": new, "config_version": "new-config"},
        ],
        "decisions": [
            {
                "id": "decision-old",
                "revision_id": "old",
                "decision_version": 1,
                "reviewer_id": "researcher",
                "action": "confirm",
            }
        ],
    }
    relation = from_relation_history(dto, history)
    graph = build_graph(
        GraphInput(datasets=(ds,), relations=(relation,), source_revision="reviewed")
    )
    trace = edge_provenance(graph, graph.edges[0].key).assertions[0]
    assert trace.effective_revision_id == "old" and trace.evidence_type == "direct"
    assert trace.dependencies == ("a", "c")
    assert trace.positive_bases == ("reviewed source",) and trace.negative_bases == ("old caution",)
    assert trace.algorithm_versions == ("reviewed-algorithm",)
    assert trace.configuration_versions == ("old-config",)
    assert trace.relation.confidence_percent is None
    assert verify_graph_provenance(graph).valid
