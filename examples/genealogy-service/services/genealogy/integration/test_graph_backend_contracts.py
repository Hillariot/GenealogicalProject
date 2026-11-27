"""C-04 adapters against actual authenticated Backend responses and stored sources."""

from genealogy_api.schemas.relationships import RelationRead
from genealogy_matching import from_artifact
from genealogy_matching.graph import GraphInput, build_graph
from genealogy_matching.graph.adapters import from_match_detail, from_relation_read
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import detail as match_detail
from test_matches import matching as matching
from test_matches import pair, seed_page
from test_uploads import api as api


def dataset(m, page):
    response = m.client.get(
        f"/api/v1/documents/{page['document_id']}/results/{page['extraction_id']}"
    )
    assert response.status_code == 200, response.text
    return from_artifact(response.json())


def test_c01_actual_confirmed_detail_projects_mentions(matching):
    m = matching
    a, b, pid = pair(m)
    detail = match_detail(m, pid)
    response = m.client.post(
        f"/api/v1/matches/{pid}/decision",
        json={"action": "confirm", "revision_id": detail["revision_id"]},
    )
    assert response.status_code == 200, response.text
    sources = (dataset(m, a), dataset(m, b))
    decision = from_match_detail(match_detail(m, pid), sources)
    graph = build_graph(
        GraphInput(datasets=sources, identities=(decision,), source_revision="backend-c01")
    )
    assert len(graph.nodes) == 1
    assert set(graph.nodes[0].mention_ids) == {a["mention_id"], b["mention_id"]}
    assert graph.nodes[0].person_id is None


def test_c02_actual_proposed_and_reviewed_relation_read(matching):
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
    value = next(v for v in values if v["type"] == "parent")
    pid = value["id"]
    source = dataset(m, page)
    for status in ("proposed", "confirmed"):
        dto = RelationRead.model_validate(value)
        relation = from_relation_read(dto)
        graph = build_graph(
            GraphInput(datasets=(source,), relations=(relation,), source_revision="backend-c02")
        )
        assert graph.projection()[0].assertions[0].status == status
        assert graph.current
        assert graph.edges[0].relationship.kind == "parent"
        if status == "proposed":
            response = m.client.post(
                f"/api/v1/relationships/{pid}/decision",
                json={
                    "revision_id": value["revision_id"],
                    "expected_decision_version": value["decision_version"],
                    "request_id": "c04-confirm",
                    "action": "confirm",
                },
            )
            assert response.status_code == 200, response.text
            value = m.client.get("/api/v1/relationships/" + pid).json()
