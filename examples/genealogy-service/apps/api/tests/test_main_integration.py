"""Check runtime boundaries between the OCR, import and C-04 changes."""

import json

import httpx
import pytest
from genealogy_api import pipeline
from genealogy_extraction import BaselineExtractor
from genealogy_matching import from_artifact
from genealogy_matching.graph import GraphInput, build_graph
from genealogy_matching.graph.adapters import from_relation_read
from test_database import empty_store as empty_store
from test_database import store as store
from test_extraction_pipeline import execute
from test_imp01_imports import gedcom, results
from test_imp01_imports import redis_endpoint as redis_endpoint
from test_imp02_tabular import sqlite_example, tabular
from test_remote_ocr import HANDLER, NODE, gateway_page, install_transport, remote_settings
from test_results import api as api
from test_results import q as q
from test_results import r as r
from test_uploads import upload

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
DOCUMENTS = "/api/v1/documents"


def test_mixed_document_sends_only_its_image_to_gateway(r, monkeypatch):
    uploaded = upload(r)
    assert uploaded.status_code == 201, uploaded.text
    document = uploaded.json()
    path = f"{DOCUMENTS}/{document['id']}"
    text = "Иванов Пётр Иванович родился 1890 года."
    added = upload(
        r,
        content=text.encode(),
        filename="text.txt",
        fields={"page_number": "2"},
        url=f"{path}/pages",
    )
    assert added.status_code == 201, added.text
    text_page_id = added.json()["id"]
    r.service.settings = r.settings.model_copy(
        update={
            "processing_handler": HANDLER,
            "nlp_extraction_enabled": True,
            "ocr_node_url": NODE,
            "ocr_node_token": remote_settings().ocr_node_token,
            "auto_relationship_inference": False,
        }
    )
    calls = []

    def gateway(request):
        calls.append(request.url.path)
        return httpx.Response(200, json=gateway_page("Сидоров Иван Иванович родился 1860 года."))

    monkeypatch.setattr(pipeline, "extraction_provider", lambda settings: BaselineExtractor())
    install_transport(monkeypatch, gateway)
    execute(r, document, kind="integration")
    assert len(calls) == 1 and calls[0].endswith("/manuscript")

    ocr = r.client.get(f"{path}/ocr").json()
    assert ocr["status"] == "completed"
    assert ocr["pages"][0]["result"]["provider"] == "gpu-node-manuscript"
    assert ocr["pages"][1]["result"] is None
    structured = r.client.get(f"{path}/structured").json()["pages"]
    assert [page["status"] for page in structured] == ["available", "available"]
    history = r.client.get(f"{path}/results").json()["artifacts"]
    source = next(artifact for artifact in history if artifact["kind"] == "source_text")
    extraction = next(
        artifact
        for artifact in history
        if artifact["kind"] == "extraction" and artifact["page_id"] == text_page_id
    )
    assert extraction["parent_version_id"] == source["id"]
    assert extraction["payload"]["data"]["request"]["text"] == text


@pytest.mark.parametrize(
    ("format", "person_count", "relation_count"),
    [
        ("gedcom", 4, 5),
        ("csv", 2, 1),
        ("sqlite", 3, 2),
    ],
)
def test_confirmed_file_import_projects_into_c04(r, tmp_path, format, person_count, relation_count):
    if format == "gedcom":
        raw = gedcom()
        preview = upload(
            r, content=raw, filename="tree.ged", fields={}, url=f"{DOCUMENTS}/gedcom/preview"
        )
        assert preview.status_code == 200, preview.text
        saved = upload(
            r,
            content=raw,
            filename="tree.ged",
            fields={"title": "GEDCOM", "preview_sha256": preview.json()["sha256"]},
            url=f"{DOCUMENTS}/gedcom/confirm",
        )
    else:
        if format == "csv":
            filename = "tree.csv"
            raw = b"id,name,parent\n1,Anna,\n2,Lev,1\n"
            mapping = {
                "people_table": "CSV",
                "people": {"id": "id", "name": "name", "mother_id": "parent"},
            }
        else:
            filename = "tree.sqlite"
            raw = sqlite_example(tmp_path / filename)
            mapping = {
                "people_table": 'People " archive',
                "people": {"id": "id", "name": "name"},
                "relationships_table": "Edges",
                "relationships": {"subject": "from", "target": "to", "kind": "type"},
            }
        review = tabular(r, "review", filename, raw, mapping=json.dumps(mapping))
        assert review.status_code == 200, review.text
        saved = tabular(
            r,
            "confirm",
            filename,
            raw,
            title=format,
            mapping=json.dumps(mapping),
            review_sha256=review.json()["sha256"],
        )

    assert saved.status_code == 201, saved.text
    document_id = saved.json()["id"]
    dataset = from_artifact(results(r, document_id)["extraction"])
    response = r.client.get("/api/v1/relationships", params={"document_id": document_id})
    assert response.status_code == 200, response.text
    graph = build_graph(
        GraphInput(
            datasets=(dataset,),
            relations=tuple(from_relation_read(item) for item in response.json()["items"]),
            source_revision=dataset.inputs[0].sha256,
        )
    )
    assert graph.current
    assert len(graph.nodes) == person_count
    assert all(
        node.identity_kind == "unresolved_mention" and node.person_id is None
        for node in graph.nodes
    )
    edges = graph.projection()
    assert len(edges) == relation_count
    assert all(assertion.status == "confirmed" for edge in edges for assertion in edge.assertions)
