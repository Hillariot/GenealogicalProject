"""C-04.5 provenance reconstruction from existing authenticated Backend APIs."""

from genealogy_api.schemas.relationships import RelationHistory, RelationRead
from genealogy_matching.graph import (
    GraphChangeEvent,
    GraphInput,
    SourceRecord,
    build_graph,
    create_graph_revision,
    edge_provenance,
    from_relation_history,
    node_provenance,
    reconstruct_graph,
    verify_graph_provenance,
)
from genealogy_matching.graph.adapters import from_match_detail
from test_database import empty_store as empty_store
from test_database import store as store
from test_graph_backend_contracts import dataset
from test_matches import detail as match_detail
from test_matches import matching as matching
from test_matches import pair, seed_page
from test_uploads import api as api


class ExistingReader:
    def __init__(self, sources, records, checkpoint):
        self.token = checkpoint
        self.sources = {
            (v.id, ds.extraction_version_id): SourceRecord(dataset=ds, current=True)
            for ds in sources
            for v in ds.inputs
        }
        self.records = records

    def checkpoint(self):
        return self.token

    def source(self, input_version_id, extraction_version_id):
        return self.sources.get((input_version_id, extraction_version_id))

    def record(self, reference):
        return self.records.get(reference.id)


def test_c02_exact_revision_decision_author_and_source_chain(matching):
    m = matching
    page = seed_page(m, "Петров Иван Петрович — сын Петров Петр Иванович.")
    response = m.client.post(
        "/api/v1/relationships/infer", json={"document_id": page["document_id"]}
    )
    assert response.status_code == 200, response.text
    values = [
        m.client.get("/api/v1/relationships/" + pid).json()
        for pid in response.json()["relationship_ids"]
    ]
    value = next(item for item in values if item["type"] == "parent")
    response = m.client.post(
        f"/api/v1/relationships/{value['id']}/decision",
        json={
            "revision_id": value["revision_id"],
            "expected_decision_version": value["decision_version"],
            "request_id": "history-confirm",
            "action": "confirm",
        },
    )
    assert response.status_code == 200, response.text
    decision_id = response.json()["decision_id"]
    dto = RelationRead.model_validate(m.client.get("/api/v1/relationships/" + value["id"]).json())
    history = RelationHistory.model_validate(m.client.get(dto.history_url).json())
    relation = from_relation_history(dto, history)
    source = dataset(m, page)
    graph = build_graph(
        GraphInput(
            datasets=(source,), relations=(relation,), source_revision="c02-source-checkpoint"
        )
    )
    trace = edge_provenance(graph, graph.edges[0].key)
    decision = next(
        ref for ref in trace.assertions[0].references if ref.kind == "relation_decision"
    )
    assert (
        decision.id == decision_id
        and decision.actor_id == "api-researcher"
        and decision.action == "confirm"
    )
    assert trace.assertions[0].evidence_type == "direct"
    records = {
        row["id"]: row
        for row in history.model_dump(mode="json")["revisions"]
        + history.model_dump(mode="json")["decisions"]
    }
    records[dto.id] = {"id": dto.id, "author_id": dto.author_id}
    from genealogy_api.models import RelationRun
    from sqlalchemy import select

    run_ids = {row["run_id"] for row in history.revisions}
    with m.engine.connect() as connection:
        runs = [
            dict(row)
            for row in connection.execute(
                select(RelationRun.__table__).where(RelationRun.id.in_(run_ids))
            ).mappings()
        ]
    records.update({row["id"]: row for row in runs})
    assert runs and all(row["result"].get("config") for row in runs)
    assert any(ref.kind == "relation_run" for ref in trace.assertions[0].references)
    reader = ExistingReader((source,), records, "c02-source-checkpoint")
    report = verify_graph_provenance(graph, reader=reader)
    assert report.valid, [(issue.code, issue.subject_id) for issue in report.issues]
    revision = create_graph_revision(
        graph,
        GraphChangeEvent(
            id=decision_id,
            kind="relation_decision",
            reason="Existing researcher confirmation",
            source_records=(decision,),
        ),
        reader=reader,
    )
    assert revision.provenance.current and revision.provenance.scope == "authoritative"
    restored = reconstruct_graph(
        (source,), relation_records=((dto, history),), source_revision="c02-source-checkpoint"
    )
    assert restored == graph
    response = m.client.post(
        f"/api/v1/relationships/{dto.id}/decision",
        json={
            "revision_id": dto.revision_id,
            "expected_decision_version": dto.decision_version,
            "request_id": "history-reject",
            "action": "reject",
        },
    )
    assert response.status_code == 200, response.text
    later_dto = RelationRead.model_validate(m.client.get("/api/v1/relationships/" + dto.id).json())
    later_history = RelationHistory.model_validate(m.client.get(dto.history_url).json())
    later = from_relation_history(later_dto, later_history)
    current_graph = build_graph(
        GraphInput(datasets=(source,), relations=(later,), source_revision="c02-later-checkpoint")
    )
    reader.token = "c02-later-checkpoint"
    reader.records.update(
        {
            row["id"]: row
            for row in later_history.model_dump(mode="json")["revisions"]
            + later_history.model_dump(mode="json")["decisions"]
        }
    )
    new_proof = next(
        ref
        for ref in edge_provenance(current_graph, current_graph.edges[0].key)
        .assertions[0]
        .references
        if ref.kind == "relation_decision"
    )
    rejected = create_graph_revision(
        current_graph,
        GraphChangeEvent(
            id=new_proof.id,
            kind="relation_decision",
            reason="Researcher rejected relationship",
            source_records=(new_proof,),
        ),
        previous=revision,
        reader=reader,
    )
    assert rejected.previous_revision_id == revision.revision_id and rejected.removed_active_edges
    assert (
        reconstruct_graph(
            (source,),
            relation_records=((dto, later_history),),
            source_revision="c02-source-checkpoint",
        )
        == graph
    )
    assert revision.snapshot.edges[0].assertions[0].status == "confirmed"
    assert not verify_graph_provenance(graph, reader=reader).current
    reader.records[decision_id] = {**reader.records[decision_id], "action": "reject"}
    assert not verify_graph_provenance(graph, reader=reader).valid
    duplicate = history.model_dump(mode="json")
    duplicate["revisions"].append(duplicate["revisions"][0])
    duplicate["revision_total"] += 1
    import pytest

    with pytest.raises(ValueError, match="Duplicate"):
        from_relation_history(dto, duplicate)


def test_c01_actual_stored_revision_and_match_decision_are_traceable(matching):
    m = matching
    a, b, pid = pair(m)
    value = match_detail(m, pid)
    response = m.client.post(
        f"/api/v1/matches/{pid}/decision",
        json={"action": "confirm", "revision_id": value["revision_id"]},
    )
    assert response.status_code == 200, response.text
    value = match_detail(m, pid)
    sources = (dataset(m, a), dataset(m, b))
    decision = from_match_detail(value, sources)
    graph = build_graph(
        GraphInput(
            datasets=sources, identities=(decision,), source_revision="c01-source-checkpoint"
        )
    )
    trace = node_provenance(graph, graph.nodes[0].key)
    assert len(trace.sources) == 2 and len(trace.mention_ids) == 2
    proof = next(ref for ref in trace.decisions if ref.kind == "match_decision")
    assert proof.id == value["decisions"][-1]["id"] and proof.actor_id == "api-researcher"
    revisions = m.client.get(value["revisions_url"]).json()["items"]
    reader = ExistingReader(
        sources,
        {row["id"]: row for row in [*revisions, *value["decisions"]]},
        "c01-source-checkpoint",
    )
    report = verify_graph_provenance(graph, reader=reader)
    assert report.valid, [(issue.code, issue.subject_id) for issue in report.issues]
    assert (
        reconstruct_graph(sources, match_details=(value,), source_revision="c01-source-checkpoint")
        == graph
    )
    stored = reader.records[decision.revision_id]
    reader.records[decision.revision_id] = {**stored, "comparison": {}}
    assert any(
        i.code == "RECORD_FINGERPRINT_MISMATCH"
        for i in verify_graph_provenance(graph, reader=reader).issues
    )
