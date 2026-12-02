"""API, immutable storage, queue and page-level OCR recovery."""

import asyncio
import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from genealogy_api import pipeline
from genealogy_api.main import create_app
from genealogy_api.models import Document, DocumentPage, ProcessingJob, User
from genealogy_api.worker import run_delivery
from genealogy_ocr.api import OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Result
from genealogy_ocr.local import LocalStorage
from sqlalchemy import update
from test_database import empty_store as empty_store
from test_database import store as store
from test_queue import deliveries, run
from test_queue import q as q
from test_queue import redis_endpoint as redis_endpoint
from test_results import enable_extraction
from test_results import r as r
from test_uploads import api as api
from test_uploads import count, image_bytes, upload


@pytest.fixture
def ocr(r, tmp_path, monkeypatch):
    config = {"adapter": {"engine": "tesseract", "weights": "fixture"}}
    LocalStorage(tmp_path).write("catalog.json", {"fixture": config})
    settings = r.settings.model_copy(
        update={
            "processing_handler": "genealogy_api.pipeline:process",
            "ocr_catalog_path": tmp_path / "catalog.json",
            "ocr_weights_root": tmp_path,
            "ocr_profile": "fixture",
        }
    )
    r.settings = r.app.state.settings = r.service.settings = r.results.settings = settings
    calls, failures = [], {}

    async def recognize(args, cwd, timeout):
        page = PageRequest.model_validate_json((cwd / "request.json").read_bytes())
        calls.append(page.page_number)
        failure = failures.get(page.page_number)
        if failure == "timeout":
            raise TimeoutError("private worker path")
        if failure == "invalid":
            LocalStorage(cwd).write("out/result.json", {"invalid": True})
            return 0

        def executor(sample, root, config, weights):
            return Result(
                schema_version="1.0",
                engine="tesseract",
                model_id="tesseract/rus",
                model_version="fixture-version",
                image_id=sample.image_id,
                image_sha256=sample.image.sha256,
                synthetic=sample.synthetic,
                recognized_text=f"Страница {sample.page_number}",
                regions=[
                    {
                        "region_id": "word-1",
                        "reading_order": 0,
                        "bbox": [1, 1, 4, 3],
                        "recognized_text": "Страница",
                    }
                ],
                runtime={"seconds": 0, "includes_model_loading": False},
                device={"kind": "cpu", "name": "cpu"},
                configuration={},
                status="success",
                errors=[],
            )

        outcome = OCRService(
            cwd, tmp_path, {"fixture": Profile.model_validate(config)}, executor=executor
        ).recognize_page(page)
        LocalStorage(cwd).write("out/result.json", outcome.model_dump(mode="json"))
        return 0

    monkeypatch.setattr(pipeline, "run_process", recognize)
    return r, calls, failures


def submit(api, path, kind="recognition"):
    response = api.client.post(f"{path}/process", json={"kind": kind})
    assert response.status_code == 202, response.text
    return response.json()


@pytest.mark.parametrize(
    "failure,error,job_error",
    [("timeout", "timeout", "OCR_TIMEOUT"), ("invalid", "OCR_INVALID_OUTPUT", "OCR_PARTIAL")],
)
def test_ordered_document_partial_and_page_retry(ocr, failure, error, job_error):
    api, calls, failures = ocr
    scans = {number: image_bytes(size=(number + 8, 8)) for number in (1, 2, 3)}
    response = upload(
        api,
        content=scans[3],
        fields={
            "kind": "metric_book",
            "title": "Метрическая книга",
            "page_number": "3",
            "repository": "ЦГА",
            "fond": "57",
            "inventory": "4",
            "archive_file": "1118",
            "archive_sheet": "12",
            "scan_number": "369",
            "source_description": "Том II",
        },
    )
    assert response.status_code == 201, response.text
    doc = response.json()
    path = f"/api/v1/documents/{doc['id']}"
    ids = {3: doc["pages"][0]["id"]}
    for number in (1, 2):
        response = upload(
            api,
            content=scans[number],
            url=f"{path}/pages",
            fields={
                "page_number": str(number),
                "archive_sheet": f"лист {number}",
                "scan_number": f"скан {number}",
            },
        )
        assert response.status_code == 201, response.text
        ids[number] = response.json()["id"]
    invalid = upload(api, content=b"not an image", url=f"{path}/pages", fields={"page_number": "4"})
    assert invalid.status_code in {415, 422}
    before = api.client.get(f"{path}/ocr").json()
    assert before["status"] == "not_processed" and before["result"] is None
    assert [item["page"]["id"] for item in before["pages"]] == list(ids[n] for n in (1, 2, 3))

    failures[2] = failure
    job = submit(api, path)
    if failure == "timeout":
        # Preserve the first partial result for subsequent page-scoped recovery.
        with api.engine.begin() as connection:
            connection.execute(
                update(ProcessingJob).where(ProcessingJob.id == job["id"]).values(max_attempts=1)
            )
    assert not run(run_delivery(deliveries(api)[-1], api.service))
    assert calls == [1, 2, 3]
    assert (
        api.client.get(f"/api/v1/jobs/{job['id']}").json()["attempts"][0]["failure_code"]
        == job_error
    )
    partial = api.client.get(f"{path}/ocr").json()
    assert partial["status"] == partial["result"]["status"] == "partial"
    assert partial["archive_reference"] == doc["archive_reference"]
    assert partial["archive_reference"]["description"] == "Том II"
    assert [page["page"]["scan_number"] for page in partial["pages"]] == ["скан 1", "скан 2", "369"]
    versions = [page["artifact_version_id"] for page in partial["pages"]]
    assert all(versions)
    page_path = f"{path}/pages/{ids[2]}/ocr"
    bad = api.client.get(page_path).json()
    assert bad["result"]["errors"] == [
        {"code": error, "message": "OCR page processing failed", "region_id": None}
    ]
    assert bad["result"]["provider"] == "tesseract"
    assert api.client.get(page_path, params={"version_id": versions[0]}).status_code == 404

    other = upload(api).json()
    assert (
        api.client.post(f"{path}/pages/{other['pages'][0]['id']}/ocr/reprocess").status_code == 404
    )
    repeat = api.client.post(f"{page_path}/reprocess")
    assert repeat.status_code == 202, repeat.text
    assert api.client.post(f"{page_path}/reprocess").status_code == 409
    assert not run(run_delivery(deliveries(api)[-1], api.service))
    retry_path = f"/api/v1/jobs/{repeat.json()['id']}"
    if failure == "timeout":
        assert api.client.get(retry_path).json()["status"] == "queued"
    else:
        retry = api.client.post(retry_path + "/retry")
        assert retry.status_code == 202, retry.text
    del failures[2]
    assert run(run_delivery(deliveries(api)[-1], api.service))
    assert calls == [1, 2, 3, 2, 2]
    recovered = api.client.get(f"{path}/ocr").json()
    assert recovered["status"] == recovered["result"]["status"] == "completed"
    assert recovered["pages"][0] == partial["pages"][0]
    assert recovered["pages"][2] == partial["pages"][2]
    assert recovered["pages"][1]["artifact_version_id"] != versions[1]
    assert api.client.get(page_path, params={"version_id": versions[1]}).json() == bad
    assert count(api, Document) == 2 and count(api, DocumentPage) == 4
    for view in recovered["pages"]:
        number = view["page"]["page_number"]
        page = view["result"]
        assert view["coordinate_space"] == "original_image_pixels"
        assert page["page_id"] == ids[number]
        assert page["image_sha256"] == hashlib.sha256(scans[number]).hexdigest()
        assert api.client.get(page["image_ref"]).content == scans[number]
        assert page["fragments"][0]["bbox"] == [1, 1, 4, 3]


@pytest.mark.parametrize("category", ["newspaper", "metric_book", "revision_list"])
def test_ocr_quality_api_round_trip(ocr, monkeypatch, category):
    api, calls, _ = ocr
    enable_extraction(api, monkeypatch)
    scans = [image_bytes(size=(width, 8)) for width in (9, 11)]
    response = upload(api, fields={"kind": category, "title": "Test OCR"}, content=scans[0])
    assert response.status_code == 201, response.text
    document = response.json()
    path = f"/api/v1/documents/{document['id']}"
    second = upload(api, url=f"{path}/pages", fields={"page_number": "2"}, content=scans[1])
    assert second.status_code == 201, second.text

    submit(api, path, "integration")
    assert run(run_delivery(deliveries(api)[-1], api.service))
    assert calls == [1, 2]
    response = api.client.get(f"{path}/ocr")
    assert response.status_code == 200, response.text
    pages = response.json()["pages"]
    assert [view["result"]["page_number"] for view in pages] == [1, 2]
    for view, original in zip(pages, scans, strict=True):
        result = view["result"]
        assert result["document_type"] == category
        assert result["image_sha256"] == hashlib.sha256(original).hexdigest()
        assert api.client.get(result["image_ref"]).content == original
        assert result["fragments"][0]["bbox"] == [1, 1, 4, 3]
        assert view["artifact_version_id"]

    structured = api.client.get(f"{path}/structured").json()["pages"]
    for view, record in zip(pages, structured, strict=True):
        assert record["status"] == "available"
        assert record["input_version_id"] == view["artifact_version_id"]
        assert record["page"]["original_text"] == view["result"]["recognized_text"]

    with api.engine.begin() as connection:
        connection.execute(
            User.__table__.insert().values(
                id="researcher", login="local-test", role="researcher", is_active=True
            )
        )
    original_path = f"{path}/results/{pages[0]['artifact_version_id']}"
    original = api.client.get(original_path).json()
    corrected_text = "Петров Иван Петрович родился около 1861 года. Въ селѣ."
    response = api.client.post(
        f"{original_path}/corrections",
        json={
            "correction_id": "ocr08-correction",
            "based_on_sha256": original["sha256"],
            "text": corrected_text,
        },
    )
    assert response.status_code == 201, response.text
    corrected = response.json()
    assert api.client.get(f"{path}/results/{corrected['id']}").json() == corrected
    assert api.client.get(original_path).json() == original
    assert api.client.get(f"{path}/structured").json()["pages"][0]["status"] == "stale"

    submit(api, path, "extraction")
    assert run(run_delivery(deliveries(api)[-1], api.service))
    assert calls == [1, 2]
    actual = api.client.get(f"{path}/structured").json()["pages"]
    assert actual[0]["status"] == "available" and actual[0]["input_version_id"] == corrected["id"]
    assert actual[0]["page"]["original_text"] == corrected_text
    assert actual[1]["input_version_id"] == pages[1]["artifact_version_id"]


def test_one_page_result_and_new_unprocessed_page(ocr):
    api, calls, _ = ocr
    doc = upload(api).json()
    path = f"/api/v1/documents/{doc['id']}"
    submit(api, path)
    assert run(run_delivery(deliveries(api)[-1], api.service))
    view = api.client.get(f"{path}/ocr").json()
    assert view["status"] == "completed"
    assert calls == [1]
    assert view["result"]["pages"] == [view["pages"][0]["result"]]
    assert upload(api, url=f"{path}/pages", fields={"page_number": "2"}).status_code == 201
    view = api.client.get(f"{path}/ocr").json()
    assert view["status"] == "partial" and view["pages"][1]["result"] is None
    assert len(view["result"]["pages"]) == 1


def test_real_tesseract_document_and_page_repeat(r, tmp_path):
    weights = os.getenv("GENEALOGY_OCR_CPU_WEIGHTS")
    executable = os.getenv("GENEALOGY_OCR_TESSERACT")
    if not weights or not executable:
        pytest.skip("Set GENEALOGY_OCR_CPU_WEIGHTS and GENEALOGY_OCR_TESSERACT for real OCR")
    LocalStorage(tmp_path).write(
        "native-catalog.json",
        {
            "native": {
                "adapter": {
                    "engine": "tesseract",
                    "weights": "tesseract",
                    "executable": executable,
                }
            }
        },
    )
    settings = r.settings.model_copy(
        update={
            "processing_handler": "genealogy_api.pipeline:process",
            "ocr_catalog_path": tmp_path / "native-catalog.json",
            "ocr_weights_root": Path(weights),
            "ocr_profile": "native",
            "max_upload_bytes": 1048576,
            "max_image_pixels": 1000000,
            "max_image_dimension": 2000,
        }
    )
    r.service.settings = settings
    app = create_app(
        settings, probes={"postgres": lambda: None, "redis": lambda: None}, database=r.database
    )
    with TestClient(
        app,
        headers=dict(r.client.headers),
        backend_options={"loop_factory": asyncio.SelectorEventLoop},
    ) as client:
        _check_real_document(r, client)


def _check_real_document(r, client):
    from types import SimpleNamespace

    api = SimpleNamespace(client=client)
    images = Path(__file__).resolve().parents[5] / "tests/ocr_benchmark/images"
    first = upload(
        api,
        content=(images / "newspaper_01.jpg").read_bytes(),
        fields={
            "kind": "newspaper",
            "title": "CPU integration",
        },
    )
    assert first.status_code == 201, first.text
    path = f"/api/v1/documents/{first.json()['id']}"
    second = upload(
        api,
        content=(images / "newspaper_02.jpg").read_bytes(),
        url=f"{path}/pages",
        fields={"page_number": "2", "archive_sheet": "12"},
    )
    assert second.status_code == 201, second.text
    submit(api, path)
    assert run(run_delivery(deliveries(r)[-1], r.service))
    document = client.get(f"{path}/ocr").json()
    assert document["status"] == "completed"
    assert [p["page_number"] for p in document["result"]["pages"]] == [1, 2]
    assert all(
        page["provider"] == "tesseract" and page["recognized_text"] and page["fragments"]
        for page in document["result"]["pages"]
    )
    page_path = f"{path}/pages/{second.json()['id']}/ocr"
    assert client.post(f"{page_path}/reprocess").status_code == 202
    assert run(run_delivery(deliveries(r)[-1], r.service))
    repeated = client.get(f"{path}/ocr").json()
    assert repeated["pages"][0] == document["pages"][0]
    assert (
        repeated["pages"][1]["artifact_version_id"] != document["pages"][1]["artifact_version_id"]
    )


def test_upload_during_scoped_job_defers_full_document(ocr):
    api, calls, failures = ocr
    settings = api.settings.model_copy(update={"auto_process_uploads": True})
    doc = upload(api).json()
    path = f"/api/v1/documents/{doc['id']}"
    page_id = doc["pages"][0]["id"]
    repeat = api.client.post(f"{path}/pages/{page_id}/ocr/reprocess")
    assert repeat.status_code == 202, repeat.text
    api.settings = api.app.state.settings = api.service.settings = settings
    added = upload(api, url=f"{path}/pages", fields={"page_number": "2"})
    assert added.status_code == 201, added.text
    job_url = f"/api/v1/jobs/{repeat.json()['id']}"
    assert api.client.get(job_url).json()["rerun_requested"] is True
    failures[1] = "timeout"
    assert not run(run_delivery(deliveries(api)[0], api.service))
    assert calls == [1]
    del failures[1]
    assert len(deliveries(api)) == 2
    assert run(run_delivery(deliveries(api)[-1], api.service))
    assert calls == [1, 1]
    assert len(deliveries(api)) == 3
    assert run(run_delivery(deliveries(api)[-1], api.service))
    assert calls == [1, 1, 1, 2]
    assert api.client.get(f"{path}/ocr").json()["status"] == "completed"
