import socket

import pytest
from genealogy_extraction import BaselineExtractor, ExtractionRequest
from genealogy_matching import from_extraction
from genealogy_search import Analysis, from_dataset


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Search unit tests must not use the network")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


@pytest.fixture
def extraction_artifact():
    result = (
        BaselineExtractor()
        .extract(
            ExtractionRequest(
                document_id="doc-1",
                page_id="page-1",
                source_id="source-1",
                input_version_id="correction-1",
                text="Петровъ Иванъ Ивановичъ родился около 1860; родился 1861",
            )
        )
        .model_dump(mode="json")
    )
    return {
        "id": "extraction-1",
        "document_id": "doc-1",
        "page_id": "page-1",
        "parent_version_id": "correction-1",
        "kind": "extraction",
        "sha256": "a" * 64,
        "payload": {
            "schema_version": "1.0",
            "stage": "extraction",
            "artifact_version_id": "extraction-1",
            "document_id": "doc-1",
            "page_id": "page-1",
            "input_version_id": "correction-1",
            "data": result,
            "source_snapshot": {
                "id": "source-1",
                "original_text": result["request"]["text"],
                "archive_description": {"fond": "synthetic-1"},
                "url": None,
            },
        },
    }


@pytest.fixture
def structured(extraction_artifact):
    payload = extraction_artifact["payload"]
    return {
        "schema_version": "1.0",
        "document_id": "doc-1",
        "pages": [
            {
                "page_id": "page-1",
                "status": "available",
                "artifact_version_id": "extraction-1",
                "input_version_id": "correction-1",
                "source": payload["source_snapshot"],
                "page": {
                    "id": "page-1",
                    "document_id": "doc-1",
                    "original_text": payload["data"]["request"]["text"],
                },
                "mentions": payload["data"]["mentions"],
                "facts": payload["data"]["facts"],
            }
        ],
    }


@pytest.fixture
def page(extraction_artifact):
    data = from_extraction(
        extraction_artifact["payload"]["data"], extraction_version_id="extraction-1"
    )
    return from_dataset(data, current=True, document_type="metric_book")


@pytest.fixture
def analysis():
    return Analysis(score=75, explanations=("Synthetic test score, not an identity probability",))


@pytest.fixture
def correction_artifact():
    text = "Исправленный текст без извлечённых упоминаний"
    return {
        "id": "correction-2",
        "document_id": "doc-1",
        "page_id": "page-1",
        "parent_version_id": "recognition-1",
        "kind": "correction",
        "sha256": "b" * 64,
        "payload": {
            "schema_version": "1.0",
            "stage": "correction",
            "artifact_version_id": "correction-2",
            "document_id": "doc-1",
            "page_id": "page-1",
            "input_version_id": "recognition-1",
            "data": {"text": text},
            "source_snapshot": {"id": "source-1", "original_text": text, "url": None},
        },
    }
