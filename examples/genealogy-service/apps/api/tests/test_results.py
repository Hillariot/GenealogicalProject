"""SQLite + opt-in real PostgreSQL and filesystem; fixture OCR is explicitly labeled."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from genealogy_api import pipeline
from genealogy_api.json_storage import JsonStorage
from genealogy_api.models import ArtifactPayload, ArtifactVersion, Document, ProcessingJob, User
from genealogy_api.ocr_process import run_process
from genealogy_api.pipeline import process
from genealogy_api.processing import LeaseLost, ProcessingContext
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.documents import OriginalImageService
from genealogy_api.services.results import ResultService, stable_id
from genealogy_api.worker import run_delivery
from genealogy_extraction import BaselineExtractor
from genealogy_ocr.adapters import EngineConfig
from genealogy_ocr.api import OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError
from test_database import empty_store as empty_store
from test_database import store as store
from test_queue import deliveries, run
from test_queue import q as q
from test_queue import redis_endpoint as redis_endpoint
from test_uploads import api as api
from test_uploads import upload

ROOT = Path(__file__).resolve().parents[5]


@pytest.fixture
def r(q, tmp_path):
    settings = q.settings.model_copy(
        update={
            "result_storage_root": tmp_path / "results",
            "processing_timeout_seconds": 180,
            "worker_job_timeout_seconds": 240,
            "job_lease_seconds": 3600,
            "job_heartbeat_seconds": 1,
            "enable_local_corrections": True,
            "ocr_python": sys.executable,
            "ocr_page_timeout_seconds": 20,
        }
    )
    q.settings = settings
    q.service.settings = settings
    q.app.state.settings = settings
    q.results = ResultService(q.database, settings, q.service)
    return q


def enable_extraction(api, monkeypatch, provider=BaselineExtractor):
    settings = api.settings.model_copy(update={"nlp_extraction_enabled": True})
    api.settings = api.service.settings = api.results.settings = api.app.state.settings = settings
    monkeypatch.setattr(pipeline, "extraction_provider", lambda settings: provider())


@pytest.fixture
def legacy_extraction(r, monkeypatch):
    pytest.importorskip("natasha")
    from genealogy_extraction import person_extractor

    enable_extraction(r, monkeypatch, person_extractor)


def context(r, claim):
    async def report(stage):
        await r.service.heartbeat(claim[0], claim[-1], stage)

    return ProcessingContext(
        claim[0],
        claim[1],
        claim[2],
        claim[3],
        claim[4],
        claim[-1],
        OriginalImageService(r.database, r.storage),
        report,
        r.results,
    )


def make_payload(
    r, ctx, page_id, text="Петров Иван Петрович родился 1860 года", status="completed"
):
    # Explicit synthetic fixture engine: no real model executed by these unit tests.
    from genealogy_ocr.data import Result

    def executor(sample, root, config, weights):
        return Result(
            schema_version="1.0",
            engine="tesseract",
            model_id="tesseract/rus",
            model_version="test-fixture-only",
            image_id=sample.image_id,
            image_sha256=sample.image.sha256,
            synthetic=True,
            recognized_text=None if status == "failed" else text,
            regions=[],
            runtime={"seconds": 0, "includes_model_loading": False},
            device={"kind": "cpu", "name": "cpu"},
            configuration={"test_only": True, "diagnostics": "secret-internal-path"},
            status="failed"
            if status == "failed"
            else "partial"
            if status == "partial"
            else "success",
            errors=[] if status == "completed" else [{"code": "test", "message": "test-only"}],
        )

    with r.engine.connect() as c:
        source_id = c.scalar(select(Document.source_id).where(Document.id == ctx.document_id))
    opened = run(ctx.originals.open(ctx.document_id, page_id))
    try:
        from PIL import Image

        with Image.open(opened.stream) as im:
            w, h = im.size
        req = PageRequest(
            processing_id=stable_id(ctx.attempt_id, page_id),
            source_ids={
                "source_id": source_id,
                "document_id": ctx.document_id,
                "page_id": page_id,
            },
            image_id=stable_id("image", page_id),
            image={
                "path": "not-read-by-fixture",
                "sha256": opened.metadata.sha256,
                "width": w,
                "height": h,
            },
            document_type="metric_book",
            page_number=1,
            source={"description": "Synthetic fixture only"},
            synthetic=True,
            model="test",
        )
        return (
            OCRService(
                r.root,
                r.root,
                {"test": Profile(adapter=EngineConfig(engine="tesseract", weights="missing"))},
                executor=executor,
            )
            .recognize_page(req)
            .model_dump(mode="json")
        )
    finally:
        opened.stream.close()


def start(r, pages=1):
    doc = upload(r).json()
    for i in range(2, pages + 1):
        assert (
            upload(
                r, url=f"/api/v1/documents/{doc['id']}/pages", fields={"page_number": str(i)}
            ).status_code
            == 201
        )
    response = r.client.post(f"/api/v1/documents/{doc['id']}/process", json={"kind": "recognition"})
    assert response.status_code == 202, response.text
    return doc, context(r, run(r.service.claim(deliveries(r)[0])))


def test_publish_read_correction_and_frozen_reextraction(r, tmp_path, monkeypatch):
    enable_extraction(r, monkeypatch)
    doc, ctx = start(r, 2)
    versions = []
    for page in ctx.page_ids:
        payload = make_payload(r, ctx, page, text="Въ селѣ: і, ѳ, ѵ, ѧ, ѫ.  ")
        version = run(r.results.publish(ctx, page, "recognition", payload))
        versions.append(version["artifact_version_id"])
        assert run(r.results.publish(ctx, page, "recognition", payload)) == version
    assert run(
        r.service.finish(
            ctx.job_id,
            ctx.execution_token,
            result=__import__("genealogy_api.processing", fromlist=["HandlerResult"]).HandlerResult(
                completed=True, stage="recognition"
            ),
        )
    )
    listing = r.client.get(f"/api/v1/documents/{doc['id']}/results").json()
    assert listing["pipeline_status"] == "incomplete_module_c" and listing["total"] == 2
    assert "secret-internal-path" not in json.dumps(listing)
    original = next(x for x in listing["artifacts"] if x["id"] == versions[0])
    assert original["payload"]["data"]["text"] == "Въ селѣ: і, ѳ, ѵ, ѧ, ѫ.  "
    with r.engine.begin() as c:
        c.execute(
            User.__table__.insert().values(
                id="researcher", login="local-test", role="researcher", is_active=True
            )
        )
    body = {
        "correction_id": "correction-one",
        "editor_id": "api-researcher",
        "based_on_sha256": original["sha256"],
        "text": "Петров Иван Петрович родился около 1861 года; место рождения: Тула\n  Въ селѣ: і, ѳ, ѵ, ѧ, ѫ.  ",
    }
    response = r.client.post(
        f"/api/v1/documents/{doc['id']}/results/{versions[0]}/corrections", json=body
    )
    assert response.status_code == 201, response.text
    corrected = response.json()
    assert corrected["parent_version_id"] == versions[0]
    assert corrected["page_id"] == ctx.page_ids[0]
    assert corrected["document_id"] == doc["id"]
    assert corrected["created_at"]
    assert corrected["payload"]["data"]["editor_id"] == "api-researcher"
    assert corrected["payload"]["data"]["text"] == body["text"]
    assert (
        r.client.post(
            f"/api/v1/documents/{doc['id']}/results/{versions[0]}/corrections", json=body
        ).json()["id"]
        == corrected["id"]
    )
    assert (
        r.client.post(
            f"/api/v1/documents/{doc['id']}/results/{versions[0]}/corrections",
            json={**body, "text": "different"},
        ).status_code
        == 409
    )
    assert r.client.get(f"/api/v1/documents/{doc['id']}/results/{versions[0]}").json() == original
    page_id = ctx.page_ids[0]
    response = r.client.post(f"/api/v1/documents/{doc['id']}/pages/{page_id}/ocr/reprocess")
    assert response.status_code == 202, response.text
    retry = context(r, run(r.service.claim(deliveries(r)[-1])))
    machine = run(
        r.results.publish(
            retry, page_id, "recognition", make_payload(r, retry, page_id, text="Новый OCR")
        )
    )
    from genealogy_api.processing import HandlerResult

    assert run(
        r.service.finish(
            retry.job_id,
            retry.execution_token,
            result=HandlerResult(completed=True, stage="recognition"),
        )
    )
    path = f"/api/v1/documents/{doc['id']}"
    assert r.client.get(f"{path}/results/{corrected['id']}").json() == corrected
    assert r.client.get(f"{path}/results/{versions[0]}").json() == original
    assert (
        r.client.get(f"{path}/pages/{page_id}/ocr").json()["result"]["recognized_text"]
        == "Новый OCR"
    )
    assert machine["artifact_version_id"] != versions[0]
    response = r.client.post(f"{path}/process", json={"kind": "extraction"})
    assert response.status_code == 202, response.text
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    result = r.client.get(f"/api/v1/documents/{doc['id']}/results?limit=100").json()
    extracted = [v for v in result["artifacts"] if v["kind"] == "extraction"]
    assert len(extracted) == 2
    selected = next(x for x in extracted if x["page_id"] == page_id)
    assert selected["parent_version_id"] == corrected["id"]
    assert selected["payload"]["data"]["request"]["text"] == body["text"]
    assert next(x for x in extracted if x["page_id"] != page_id)["parent_version_id"] == versions[1]
    structured = r.client.get(f"{path}/structured").json()
    assert structured["pages"][0]["status"] == "available"
    assert structured["pages"][0]["input_version_id"] == corrected["id"]

    # A historical version is still a legal explicit input, even after a correction.
    response = r.client.post(f"{path}/reprocess", json={"input_version_ids": versions})
    assert response.status_code == 202, response.text
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    history = r.client.get(f"{path}/results?limit=100").json()["artifacts"]
    assert any(x["kind"] == "extraction" and x["parent_version_id"] == versions[0] for x in history)
    current = r.client.get(f"{path}/structured").json()["pages"][0]
    assert current["input_version_id"] == corrected["id"] and current["status"] == "available"

    # A full integration job also uses the correction after publishing fresh OCR.
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        '{"test":{"adapter":{"engine":"tesseract","weights":"test"}}}', encoding="utf-8"
    )
    settings = r.settings.model_copy(
        update={"ocr_catalog_path": catalog, "ocr_weights_root": tmp_path, "ocr_profile": "test"}
    )
    r.service.settings = r.app.state.settings = r.results.settings = settings
    queued = r.client.post(f"{path}/process", json={"kind": "integration"})
    assert queued.status_code == 202, queued.text
    claimed = run(r.service.claim(deliveries(r)[-1]))
    integration = context(r, claimed)
    fixtures = {
        pid: make_payload(r, integration, pid, text="Ещё один автоматический текст")
        for pid in integration.page_ids
    }
    from genealogy_ocr.api import PageOutcome

    async def recognize_page(args, work, settings, page, catalog):
        return PageOutcome.model_validate(fixtures[page.source_ids.page_id])

    monkeypatch.setattr(pipeline, "recognize_page", recognize_page)
    run(pipeline.process(integration))
    integrated = run(r.results.published(integration, page_id, "extraction"))
    assert integrated["input_version_id"] == corrected["id"]
    assert integrated["data"]["request"]["text"] == body["text"]
    facts = [f for v in extracted for f in v["payload"]["data"]["facts"]]
    assert any(
        f["value"]["precision"] == "approximate" and f["value"]["value"] == "1861" for f in facts
    )
    assert all(f["source_refs"][0]["document_id"] == doc["id"] for f in facts)


def test_lost_lease_refuses_publication_and_payload_mutation(r):
    doc, ctx = start(r)
    page = ctx.page_ids[0]
    data = make_payload(r, ctx, page)
    with r.engine.begin() as c:
        c.execute(
            ProcessingJob.__table__.update()
            .where(ProcessingJob.id == ctx.job_id)
            .values(lease_expires_at=text("CURRENT_TIMESTAMP"))
        )
    with pytest.raises(LeaseLost):
        run(r.results.publish(ctx, page, "recognition", data))
    with r.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(ArtifactPayload)) == 0
    assert not list(r.settings.result_storage_root.glob("json_*"))
    assert run(r.service.recover()) == 1


def test_ambiguous_commit_retains_blob_and_idempotent_reconciliation(r):
    _, ctx = start(r)
    page = ctx.page_ids[0]
    data = make_payload(r, ctx, page)

    # Inject metadata commit failure after blob fsync, before transaction acknowledgement.
    def fail(connection):
        raise RuntimeError("injected commit failure")

    event.listen(r.database.engine.sync_engine, "commit", fail)
    with pytest.raises(RuntimeError):
        run(r.results.publish(ctx, page, "recognition", data))
    event.remove(r.database.engine.sync_engine, "commit", fail)
    blobs = list(r.settings.result_storage_root.glob("json_*"))
    assert len(blobs) == 1
    with r.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(ArtifactPayload)) == 0
    # Adopt exact content on retry; do not overwrite/delete the possibly committed blob.
    version = run(r.results.publish(ctx, page, "recognition", data))
    assert len(list(r.settings.result_storage_root.glob("json_*"))) == 1
    assert run(r.results.get(ctx.document_id, version["artifact_version_id"])).kind == "recognition"


def test_json_write_failure_and_integrity_and_paths(r, monkeypatch):
    _, ctx = start(r)
    page = ctx.page_ids[0]
    data = make_payload(r, ctx, page)

    def fail(*args):
        raise ServiceError(503, "injected storage failure")

    original = r.results.storage.put
    monkeypatch.setattr(r.results.storage, "put", fail)
    with pytest.raises(ServiceError):
        run(r.results.publish(ctx, page, "recognition", data))
    with r.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(ArtifactVersion)) == 0
    monkeypatch.setattr(r.results.storage, "put", original)
    v = run(r.results.publish(ctx, page, "recognition", data))
    path = next(r.settings.result_storage_root.glob("json_*"))
    path.write_bytes(b"corrupt")
    assert (
        r.client.get(
            f"/api/v1/documents/{ctx.document_id}/results/{v['artifact_version_id']}"
        ).status_code
        == 503
    )
    with pytest.raises(ServiceError):
        r.results.storage.read_bytes("../escape")
    with pytest.raises(ServiceError):
        JsonStorage(r.settings.result_storage_root, max_bytes=2).put({"too": "large"})


def test_unknown_results_and_invalid_corrections(r):
    assert r.client.get("/api/v1/documents/missing/results").status_code == 404
    doc, ctx = start(r)
    assert r.client.get(f"/api/v1/documents/{doc['id']}/results/missing").status_code == 404
    assert (
        r.client.post(
            f"/api/v1/documents/{doc['id']}/reprocess", json={"input_version_ids": ["missing"]}
        ).status_code
        == 409
    )  # active job


def test_subprocess_cancellation_and_timeout(tmp_path):
    pid = tmp_path / "pid"
    script = "import os,time,subprocess,sys; from pathlib import Path; child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(120)']); Path('child-pid').write_text(str(child.pid)); Path('pid').write_text(str(os.getpid())); time.sleep(120)"

    async def exercise():
        task = asyncio.create_task(run_process([sys.executable, "-c", script], tmp_path, 30))
        for _ in range(100):
            if pid.exists():
                break
            await asyncio.sleep(0.05)
        assert pid.exists()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # OS-level process existence check, rather than a mocked cancellation assertion.
        if os.name == "nt":
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid.read_text()))
            if handle:
                code = ctypes.c_ulong()
                ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                ctypes.windll.kernel32.CloseHandle(handle)
                assert code.value != 259
        else:
            with pytest.raises(ProcessLookupError):
                os.kill(int(pid.read_text()), 0)
        child_pid = int((tmp_path / "child-pid").read_text())
        if os.name == "nt":
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, child_pid)
            if handle:
                code = ctypes.c_ulong()
                ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                ctypes.windll.kernel32.CloseHandle(handle)
                assert code.value != 259
        else:
            # A killed child may briefly be a zombie until reaped; no execution survives.
            status = Path(f"/proc/{child_pid}/stat")
            assert not status.exists() or status.read_text().split()[2] == "Z"
        with pytest.raises(TimeoutError):
            await run_process([sys.executable, "-c", "import time;time.sleep(120)"], tmp_path, 0.2)

    run(exercise())


def test_real_pipeline_worker_process(r, tmp_path, monkeypatch):
    """Actual JPEG -> SDK -> external Tesseract -> extraction -> PostgreSQL, with an explicitly emulated TCP broker when configured."""
    native = os.getenv("GENEALOGY_TEST_REAL_OCR_ROOT")
    if not native or r.engine.dialect.name != "postgresql":
        pytest.skip("Explicit real Tesseract root and PostgreSQL required")
    from fastapi.testclient import TestClient
    from genealogy_api.main import create_app
    from test_queue import worker_process

    base = Path(native).resolve()
    assert (base / "runtime/tesseract.exe").is_file() and (
        base / "weights/tesseract/rus.traineddata"
    ).is_file()
    repository = Path(__file__).resolve().parents[5]
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "real": {
                    "adapter": {
                        "engine": "tesseract",
                        "weights": "tesseract",
                        "executable": str(base / "runtime/tesseract.exe"),
                        "timeout_seconds": 30,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    settings = r.settings.model_copy(
        update={
            "processing_handler": "genealogy_api.pipeline:process",
            "processing_timeout_seconds": 300,
            "worker_job_timeout_seconds": 330,
            "job_lease_seconds": 90,
            "job_heartbeat_seconds": 1,
            "max_upload_bytes": 1048576,
            "max_image_pixels": 1000000,
            "max_image_dimension": 2000,
            "ocr_catalog_path": catalog,
            "ocr_weights_root": base / "weights",
            "ocr_profile": "real",
            "ocr_python": sys.executable,
            "result_storage_root": tmp_path / "real-results",
        }
    )
    r.settings = settings
    r.service.settings = settings
    r.transport.settings = settings
    app = create_app(
        settings, probes={"postgres": lambda: None, "redis": lambda: None}, database=r.database
    )
    for key, value in {
        "OCR_CATALOG_PATH": str(catalog),
        "OCR_WEIGHTS_ROOT": str(base / "weights"),
        "OCR_PROFILE": "real",
        "OCR_PYTHON": sys.executable,
        "RESULT_STORAGE_ROOT": str(settings.result_storage_root),
        "MAX_IMAGE_PIXELS": "1000000",
        "MAX_IMAGE_DIMENSION": "2000",
        "MAX_UPLOAD_BYTES": "1048576",
    }.items():
        monkeypatch.setenv(key, value)
    with TestClient(
        app,
        headers=dict(r.client.headers),
        backend_options={"loop_factory": asyncio.SelectorEventLoop},
    ) as client:
        first = (repository / "tests/ocr_benchmark/images/newspaper_01.jpg").read_bytes()
        second = (repository / "tests/ocr_benchmark/images/newspaper_02.jpg").read_bytes()
        response = client.post(
            "/api/v1/documents",
            data={
                "kind": "newspaper",
                "title": "Real OCR integration test",
                "repository": "Local test archive",
                "fond": "test-fond",
            },
            files={"file": ("first.jpg", first, "image/jpeg")},
        )
        assert response.status_code == 201, response.text
        doc = response.json()
        added = client.post(
            f"/api/v1/documents/{doc['id']}/pages",
            data={"page_number": "2"},
            files={"file": ("second.jpg", second, "image/jpeg")},
        )
        assert added.status_code == 201, added.text
        requested = client.post(
            f"/api/v1/documents/{doc['id']}/process", json={"kind": "integration"}
        )
        assert requested.status_code == 202, requested.text
        assert run(r.service.dispatch_once(r.transport)) == 1
        with worker_process(
            r,
            tmp_path,
            handler="genealogy_api.pipeline:process",
            lease=90,
            processing_timeout=300,
            job_timeout=330,
        ) as (
            child,
            log,
            kill,
        ):
            assert child.wait(timeout=300) == 0, log.read_text(errors="replace")
        state = client.get(f"/api/v1/jobs/{requested.json()['id']}").json()
        assert state["status"] == "completed", (state, log.read_text(errors="replace"))
        listing = client.get(f"/api/v1/documents/{doc['id']}/results?limit=100").json()
        assert len(listing["artifacts"]) == 4, listing
        structured = client.get(f"/api/v1/documents/{doc['id']}/structured").json()
        assert structured["genealogy_status"] == "matching_available"
        assert len(structured["pages"]) == 2 and all(
            p["status"] == "available" for p in structured["pages"]
        )
        assert sum(len(p["mentions"]) for p in structured["pages"]) > 0
        from jsonschema import Draft202012Validator

        for page_result in structured["pages"]:
            for name, values in [
                ("Source", [page_result["source"]]),
                ("DocumentPage", [page_result["page"]]),
                ("PersonMention", page_result["mentions"]),
                ("FactAssertion", page_result["facts"]),
            ]:
                schema = json.loads(
                    (repository / f"examples/genealogy-service/contracts/{name}.json").read_text(
                        encoding="utf-8"
                    )
                )["output_schema"]
                for value in values:
                    Draft202012Validator(schema).validate(value)

        for page, payload in zip([doc["pages"][0], added.json()], [first, second], strict=True):
            assert client.get(page["image_url"]).content == payload
        # Persist reviewable evidence outside project; test IDs are not production records.
        evidence = {
            "real_model": True,
            "broker": "real Redis" if r.real_redis else "fakeredis TCP emulator",
            "job": state,
            "results": listing,
            "structured": structured,
        }
        from tempfile import NamedTemporaryFile

        output = repository / ".verification/b03-real-chain.json"
        with NamedTemporaryFile("w", encoding="utf-8", dir=output.parent, delete=False) as f:
            json.dump(evidence, f, ensure_ascii=False, indent=2, default=str)
            temp = Path(f.name)
        temp.replace(output)


def test_partial_payload_preserved_and_structured_view_stale(r):
    _, ctx = start(r)
    page = ctx.page_ids[0]
    payload = run(
        r.results.publish(ctx, page, "recognition", make_payload(r, ctx, page, status="partial"))
    )
    dto = run(r.results.get(ctx.document_id, payload["artifact_version_id"]))
    assert dto.payload["data"]["status"] == "partial" and dto.payload["data"]["text"]
    with r.engine.begin() as c:
        with pytest.raises(DBAPIError):
            c.execute(ArtifactPayload.__table__.update().values(payload={"mutated": True}))
    # No extractor execution is claimed merely by saving a partial OCR result.
    view = r.client.get(f"/api/v1/documents/{ctx.document_id}/structured").json()
    assert view["pages"][0]["status"] == "not_extracted"


def test_lease_expiring_during_blob_write_is_not_published(r, monkeypatch):
    import time

    _, ctx = start(r)
    page = ctx.page_ids[0]
    data = make_payload(r, ctx, page)
    from datetime import UTC, datetime, timedelta

    with r.engine.begin() as c:
        c.execute(
            ProcessingJob.__table__.update()
            .where(ProcessingJob.id == ctx.job_id)
            .values(lease_expires_at=datetime.now(UTC) + timedelta(seconds=2))
        )
    original = r.results.storage.put

    def slow(payload):
        value = original(payload)
        time.sleep(3.2)
        return value

    monkeypatch.setattr(r.results.storage, "put", slow)
    with pytest.raises(LeaseLost):
        run(r.results.publish(ctx, page, "recognition", data))
    with r.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(ArtifactPayload)) == 0
    assert list(
        r.settings.result_storage_root.glob("json_*")
    )  # retained immutable orphan, never falsely published


def test_pipeline_partial_then_retry_keeps_all_versions(r, tmp_path, monkeypatch):
    _check_pipeline_partial_then_retry_keeps_all_versions(r, tmp_path, monkeypatch)


def test_pipeline_partial_then_retry_with_noncanonical_temp(r, tmp_path, monkeypatch):
    from contextlib import contextmanager

    temporary_directory = pipeline.TemporaryDirectory

    @contextmanager
    def noncanonical_directory(*args, **kwargs):
        with temporary_directory(*args, **kwargs) as temp:
            path = Path(temp)
            # Same directory with a different spelling, like Windows 8.3 TEMP aliases.
            # This exercises canonicalization on every platform without symlinks.
            alias = path / ".." / path.name
            assert alias != alias.resolve()
            yield str(alias)

    monkeypatch.setattr(pipeline, "TemporaryDirectory", noncanonical_directory)
    _check_pipeline_partial_then_retry_keeps_all_versions(r, tmp_path, monkeypatch)


def _check_pipeline_partial_then_retry_keeps_all_versions(r, tmp_path, monkeypatch):
    """Explicit mocked process transport; model output is a synthetic fixture, not real OCR."""
    from types import SimpleNamespace

    enable_extraction(r, monkeypatch)
    doc = upload(r).json()
    queued = r.client.post(f"/api/v1/documents/{doc['id']}/process", json={"kind": "integration"})
    assert queued.status_code == 202
    ctx = SimpleNamespace(job_id=queued.json()["id"])
    config = tmp_path / "fixture-catalog.json"
    config.write_text(
        json.dumps({"test": {"adapter": {"engine": "tesseract", "weights": "not-executed"}}}),
        encoding="utf-8",
    )
    r.settings = r.settings.model_copy(
        update={"ocr_catalog_path": config, "ocr_weights_root": tmp_path, "ocr_profile": "test"}
    )
    r.service.settings = r.settings
    r.app.state.settings = r.settings
    stage = ["partial"]

    async def fixture_process(args, cwd, timeout):
        # Deliberately mocked transport with typed, request-bound fixture output.
        from genealogy_ocr.data import Result

        request = PageRequest.model_validate_json((cwd / "request.json").read_bytes())

        def executor(sample, root, config, weights):
            return Result(
                schema_version="1.0",
                engine="tesseract",
                model_id="tesseract/rus",
                model_version="fixture-only",
                image_id=sample.image_id,
                image_sha256=sample.image.sha256,
                synthetic=sample.synthetic,
                recognized_text="Петров Иван Петрович родился 1860 года",
                regions=[],
                runtime={"seconds": 0, "includes_model_loading": False},
                device={"kind": "cpu", "name": "cpu"},
                configuration={"fixture": True},
                status="partial" if stage[0] == "partial" else "success",
                errors=[{"code": "fixture", "message": "fixture partial"}]
                if stage[0] == "partial"
                else [],
            )

        payload = OCRService(
            cwd,
            tmp_path,
            {"test": Profile(adapter=EngineConfig(engine="tesseract", weights="missing"))},
            executor=executor,
        ).recognize_page(request)
        (cwd / "out").mkdir()
        (cwd / "out/result.json").write_text(payload.model_dump_json(), encoding="utf-8")
        return 2 if stage[0] != "completed" else 0

    monkeypatch.setattr(pipeline, "run_process", fixture_process)
    assert not run(run_delivery(deliveries(r)[0], r.service, pipeline.process))
    state = r.client.get(f"/api/v1/jobs/{ctx.job_id}").json()
    assert state["status"] == "failed", state
    assert state["attempts"][0]["failure_code"] == "OCR_PARTIAL", state
    first = r.client.get(f"/api/v1/documents/{doc['id']}/results").json()
    assert first["total"] == 2  # Integration retains extraction for usable partial OCR.
    assert (
        next(a for a in first["artifacts"] if a["kind"] == "recognition")["payload"]["data"][
            "status"
        ]
        == "partial"
    )
    assert r.client.post(f"/api/v1/jobs/{ctx.job_id}/retry").status_code == 202
    stage[0] = "completed"
    assert run(run_delivery(deliveries(r)[-1], r.service, pipeline.process))
    final = r.client.get(f"/api/v1/documents/{doc['id']}/results").json()
    assert final["total"] == 4 and len({v["attempt_id"] for v in final["artifacts"]}) == 2
    assert {
        v["payload"]["data"]["status"] for v in final["artifacts"] if v["kind"] == "recognition"
    } == {"partial", "completed"}
    state = r.client.get(f"/api/v1/jobs/{ctx.job_id}").json()
    assert state["status"] == "completed" and state["attempt_count"] == 2
    assert [a["failure_code"] for a in state["attempts"]] == ["OCR_PARTIAL", None]
    assert (
        r.client.get(f"/api/v1/documents/{doc['id']}/results/{first['artifacts'][0]['id']}").json()
        == first["artifacts"][0]
    )


def test_a015_migration_preserves_existing_rows(empty_store):
    from alembic import command
    from alembic.config import Config

    engine = empty_store[0]
    api_root = Path(__file__).resolve().parents[1]
    with engine.begin() as c:
        config = Config(str(api_root / "alembic.ini"))
        config.attributes["connection"] = c
        command.upgrade(config, "0002_a014")
        c.execute(
            text(
                "INSERT INTO documents(id,kind,title) VALUES ('retained','other','Retained source')"
            )
        )
        c.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,status,stage) VALUES ('legacy-job','retained','recognition','queued','pending')"
            )
        )
    with engine.begin() as c:
        config = Config(str(api_root / "alembic.ini"))
        config.attributes["connection"] = c
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        assert (
            c.scalar(text("SELECT title FROM documents WHERE id='retained'")) == "Retained source"
        )
        assert (
            c.scalar(text("SELECT input_version_ids FROM processing_jobs WHERE id='legacy-job'"))
            is None
        )
        assert c.scalar(text("SELECT count(*) FROM artifact_payloads")) == 0
        assert (
            c.scalar(text("SELECT version_num FROM alembic_version"))
            == "0014_a052_job_page_integrity"
        )


def test_authenticated_correction_author_cannot_be_spoofed_and_history_is_immutable(r):
    doc, ctx = start(r)
    page = ctx.page_ids[0]
    value = run(r.results.publish(ctx, page, "recognition", make_payload(r, ctx, page)))
    original = r.client.get(
        f"/api/v1/documents/{doc['id']}/results/{value['artifact_version_id']}"
    ).json()
    endpoint = f"/api/v1/documents/{doc['id']}/results/{original['id']}/corrections"
    body = {
        "correction_id": "first",
        "based_on_sha256": original["sha256"],
        "text": "First manual version",
    }
    with r.engine.begin() as c:
        c.execute(
            User.__table__.insert().values(
                id="another-researcher", login="another", role="researcher", is_active=True
            )
        )
    assert (
        r.client.post(endpoint, json={**body, "editor_id": "another-researcher"}).status_code == 403
    )
    response = r.client.post(endpoint, json=body)
    assert response.status_code == 201, response.text
    first = response.json()
    assert first["payload"]["data"]["editor_id"] == "api-researcher"
    with r.engine.connect() as c:
        assert (
            c.scalar(select(ArtifactVersion.author_id).where(ArtifactVersion.id == first["id"]))
            == "api-researcher"
        )
    second_endpoint = f"/api/v1/documents/{doc['id']}/results/{first['id']}/corrections"
    response = r.client.post(
        second_endpoint,
        json={
            "correction_id": "second",
            "based_on_sha256": first["sha256"],
            "text": "Second manual version",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["parent_version_id"] == first["id"]
    assert (
        r.client.get(f"/api/v1/documents/{doc['id']}/results/{original['id']}").json() == original
    )
    assert r.client.get(f"/api/v1/documents/{doc['id']}/results/{first['id']}").json() == first
    assert r.client.get(f"/api/v1/documents/{doc['id']}/results").json()["total"] == 3


@pytest.mark.usefixtures("legacy_extraction")
def test_ext01_multiple_pages_mentions_geometry_and_corrected_text(r, monkeypatch):
    """Real Natasha -> existing immutable artifacts -> structured API, without identity merge."""
    import socket

    from genealogy_api.processing import HandlerResult
    from genealogy_ocr.data import digest_json

    def offline(*args, **kwargs):
        raise AssertionError("EXT-01 inference must remain offline")

    monkeypatch.setattr(socket, "create_connection", offline)
    doc, ctx = start(r, 2)
    versions = []
    text = "Ивана Петрова и жены его Анны упомянули в записи."
    for page_id in ctx.page_ids:
        payload = make_payload(r, ctx, page_id, text=text)
        attempt = payload["attempts"][-1]
        attempt["result"]["regions"] = [
            {
                "region_id": "text-line",
                "reading_order": 0,
                "bbox": [0, 0, 8, 8],
                "recognized_text": text,
            }
        ]
        attempt["result_sha256"] = digest_json(attempt["result"])
        versions.append(run(r.results.publish(ctx, page_id, "recognition", payload)))
    assert run(
        r.service.finish(
            ctx.job_id,
            ctx.execution_token,
            result=HandlerResult(completed=True, stage="recognition"),
        )
    )
    path = f"/api/v1/documents/{doc['id']}"
    response = r.client.post(f"{path}/process", json={"kind": "extraction"})
    assert response.status_code == 202, response.text
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    artifacts = r.client.get(f"{path}/results?limit=100").json()["artifacts"]
    extracted = [a for a in artifacts if a["kind"] == "extraction"]
    assert len(extracted) == 2
    ids = []
    for artifact in extracted:
        data = artifact["payload"]["data"]
        assert data["extractor"] == "historical-records-1.0"
        assert [m["original_text"] for m in data["mentions"]] == ["Ивана Петрова", "Анны"]
        assert all(m["person_id"] is None for m in data["mentions"])
        assert len(data["locations"]) == 2
        assert all(loc["fragment"]["bbox"] == [0, 0, 8, 8] for loc in data["locations"])
        assert all(m["source_refs"][0]["page_id"] == artifact["page_id"] for m in data["mentions"])
        ids.extend(m["id"] for m in data["mentions"])
    assert len(set(ids)) == 4
    assert [len(p["mentions"]) for p in r.client.get(f"{path}/structured").json()["pages"]] == [
        2,
        2,
    ]

    original = r.client.get(f"{path}/results/{versions[0]['artifact_version_id']}").json()
    response = r.client.post(
        f"{path}/results/{original['id']}/corrections",
        json={
            "correction_id": "ext01-corrected",
            "based_on_sha256": original["sha256"],
            "text": "Вдова Анна.",
        },
    )
    assert response.status_code == 201, response.text
    correction = response.json()
    assert r.client.post(f"{path}/process", json={"kind": "extraction"}).status_code == 202
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    artifacts = r.client.get(f"{path}/results?limit=100").json()["artifacts"]
    corrected = next(
        a
        for a in artifacts
        if a["kind"] == "extraction" and a["parent_version_id"] == correction["id"]
    )
    assert [m["original_text"] for m in corrected["payload"]["data"]["mentions"]] == ["Анна"]
    assert corrected["payload"]["data"]["locations"] == []
    assert corrected["payload"]["data"]["request"]["fragments"] == []
    assert all(any(current["id"] == old["id"] for current in artifacts) for old in extracted)


@pytest.mark.usefixtures("legacy_extraction")
def test_ext03_facts_pass_real_extraction_storage_structured_and_matching_adapters(r):
    from genealogy_api.processing import HandlerResult
    from genealogy_matching import from_artifact

    doc, ctx = start(r, 2)
    texts = [
        "Крестьянинъ Иванъ Петровичъ Сидоровъ 30 лѣтъ; пол: мужской; родился 12 мая 1860 года в Туле.",
        "Анна Ивановна Петрова умерла около 1900 года в Петрограде; место рождения: неизвестно.",
    ]
    for page_id, page_text in zip(ctx.page_ids, texts, strict=True):
        run(
            r.results.publish(
                ctx, page_id, "recognition", make_payload(r, ctx, page_id, text=page_text)
            )
        )
    assert run(
        r.service.finish(
            ctx.job_id,
            ctx.execution_token,
            result=HandlerResult(completed=True, stage="recognition"),
        )
    )
    path = f"/api/v1/documents/{doc['id']}"
    response = r.client.post(f"{path}/process", json={"kind": "extraction"})
    assert response.status_code == 202, response.text
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    artifacts = r.client.get(f"{path}/results?limit=100").json()["artifacts"]
    extracted = {a["page_id"]: a for a in artifacts if a["kind"] == "extraction"}
    first = extracted[ctx.page_ids[0]]
    second = extracted[ctx.page_ids[1]]
    facts = first["payload"]["data"]["facts"]
    assert (
        next(f for f in facts if f["predicate"] == "birth_date")["value"]["value"] == "1860-05-12"
    )
    assert next(f for f in facts if f["predicate"] == "age")["value"]["original"] == "30 лѣтъ"
    assert next(f for f in facts if f["predicate"] == "birth_place")["value"]["original"] == "Туле"
    others = second["payload"]["data"]["facts"]
    assert (
        next(f for f in others if f["predicate"] == "death_date")["value"]["precision"]
        == "approximate"
    )
    unknown = next(f for f in others if f["predicate"] == "birth_place")
    assert unknown["value"]["value"] is None and unknown["value"]["precision"] == "unknown"
    assert all(f["source_refs"][0]["page_id"] == ctx.page_ids[0] for f in facts)
    assert all(f["source_refs"][0]["page_id"] == ctx.page_ids[1] for f in others)
    assert len(from_artifact(first).facts) == len(facts)
    assert len(from_artifact(second).facts) == len(others)
    structured = r.client.get(f"{path}/structured").json()
    assert [p["status"] for p in structured["pages"]] == ["available", "available"]
    assert {f["id"] for p in structured["pages"] for f in p["facts"]} == {
        f["id"] for f in [*facts, *others]
    }


def historical_pages(r, continuation_title="Продолжение записи №12. Рождение"):
    from genealogy_api.processing import HandlerResult

    doc, ctx = start(r, 2)
    texts = [
        "Запись №12. Рождение\nРодившийся: Николай\nОтец: Иван Петрович Сидоров\nДата рождения: 12 мая 1860 года",
        continuation_title
        + "\nРодившийся: Николай\nМать: Анна Ивановна Сидорова\nДата рождения: около 1861 года",
    ]
    originals = []
    for page_id, page_text in zip(ctx.page_ids, texts, strict=True):
        originals.append(
            run(
                r.results.publish(
                    ctx, page_id, "recognition", make_payload(r, ctx, page_id, text=page_text)
                )
            )
        )
    assert run(
        r.service.finish(
            ctx.job_id,
            ctx.execution_token,
            result=HandlerResult(completed=True, stage="recognition"),
        )
    )
    path = f"/api/v1/documents/{doc['id']}"
    response = r.client.post(f"{path}/process", json={"kind": "extraction"})
    assert response.status_code == 202, response.text
    return doc, ctx, texts, originals


@pytest.mark.usefixtures("legacy_extraction")
def test_ext04_pipeline_persists_record_continuation_and_independent_source_facts(r):
    from genealogy_matching import from_artifact

    doc, ctx, texts, originals = historical_pages(r)
    path = f"/api/v1/documents/{doc['id']}"
    before = {
        original["artifact_version_id"]: r.client.get(
            f"{path}/results/{original['artifact_version_id']}"
        ).json()
        for original in originals
    }
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    artifacts = r.client.get(f"{path}/results?limit=100").json()["artifacts"]
    pages = {a["page_id"]: a for a in artifacts if a["kind"] == "extraction"}
    first, second = [pages[pid] for pid in ctx.page_ids]
    a, b = first["payload"]["data"], second["payload"]["data"]
    assert a["records"][0]["id"] == b["records"][0]["id"]
    previous = b["records"][0]["continuation_of"]
    assert previous["input_version_id"] == originals[0]["artifact_version_id"]
    assert previous["source_ref"]["page_id"] == ctx.page_ids[0]
    assert previous["source_ref"]["quote"] == "Запись №12. Рождение"
    assert set(a["records"][0]["mention_ids"]).isdisjoint(b["records"][0]["mention_ids"])
    for index, artifact in enumerate([first, second]):
        data = artifact["payload"]["data"]
        assert data["request"]["text"] == texts[index]
        assert data["request"]["page_number"] == index + 1
        assert artifact["parent_version_id"] == originals[index]["artifact_version_id"]
        assert len(from_artifact(artifact).facts) == len(data["facts"])
    assert [f["value"]["value"] for f in a["facts"] if f["predicate"] == "birth_date"] == [
        "1860-05-12"
    ]
    assert [f["value"]["value"] for f in b["facts"] if f["predicate"] == "birth_date"] == ["1861"]
    assert (
        next(f for f in b["facts"] if f["predicate"] == "birth_date")["value"]["precision"]
        == "approximate"
    )
    structured = r.client.get(f"{path}/structured").json()
    assert {f["id"] for p in structured["pages"] for f in p["facts"]} == {
        f["id"] for f in [*a["facts"], *b["facts"]]
    }
    for original in originals:
        current = r.client.get(f"{path}/results/{original['artifact_version_id']}").json()
        assert current == before[original["artifact_version_id"]]


@pytest.mark.parametrize("title", ["Продолжение записи №12. Рождение", "Продолжение записи №12"])
def test_ext04_publication_rejects_forged_continuation_evidence(r, title):
    import copy

    pytest.importorskip("natasha")
    from genealogy_extraction import ExtractionRequest, person_extractor

    doc, _, texts, originals = historical_pages(r, title)
    ctx = context(r, run(r.service.claim(deliveries(r)[-1])))
    requests = [
        ExtractionRequest(
            document_id=doc["id"],
            page_id=pid,
            source_id=originals[i]["data"]["source"]["ids"]["source_id"],
            input_version_id=originals[i]["artifact_version_id"],
            text=texts[i],
            document_type="metric_book",
            page_number=i + 1,
        )
        for i, pid in enumerate(ctx.page_ids)
    ]
    a, b = person_extractor().extract_pages(requests)
    run(
        r.results.publish(
            ctx,
            a.request.page_id,
            "extraction",
            a.model_dump(mode="json"),
            parent_id=a.request.input_version_id,
        )
    )
    for field, value in [("input_version_id", "other-frozen-input"), ("quote", "invented header")]:
        forged = copy.deepcopy(b.model_dump(mode="json"))
        previous = forged["records"][0]["continuation_of"]
        (previous["source_ref"] if field == "quote" else previous)[field] = value
        with pytest.raises(ServiceError, match="Continuation evidence differs"):
            run(
                r.results.publish(
                    ctx,
                    b.request.page_id,
                    "extraction",
                    forged,
                    parent_id=b.request.input_version_id,
                )
            )
    accepted = run(
        r.results.publish(
            ctx,
            b.request.page_id,
            "extraction",
            b.model_dump(mode="json"),
            parent_id=b.request.input_version_id,
        )
    )
    assert (
        accepted["data"]["records"][0]["continuation_of"]
        == b.model_dump(mode="json")["records"][0]["continuation_of"]
    )


@pytest.mark.parametrize("action", ["confirm", "reject"])
@pytest.mark.usefixtures("legacy_extraction")
def test_ext05_real_reextraction_keeps_human_decision_and_reviewed_revision(r, action):
    from genealogy_api.processing import HandlerResult

    doc, ctx = start(r)
    page_id = ctx.page_ids[0]
    text = "Петров Иван Петрович являлся сыном Петров Петр Иванович."
    run(r.results.publish(ctx, page_id, "recognition", make_payload(r, ctx, page_id, text=text)))
    assert run(
        r.service.finish(
            ctx.job_id,
            ctx.execution_token,
            result=HandlerResult(completed=True, stage="recognition"),
        )
    )
    path = f"/api/v1/documents/{doc['id']}"
    assert r.client.post(f"{path}/process", json={"kind": "extraction"}).status_code == 202
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    output = r.client.post("/api/v1/relationships/infer", json={"document_id": doc["id"]})
    assert output.status_code == 200, output.text
    details = [
        r.client.get(f"/api/v1/relationships/{rid}").json()
        for rid in output.json()["relationship_ids"]
    ]
    before = next(d for d in details if d["type"] == "parent")
    pid = before["id"]
    decision = r.client.post(
        f"/api/v1/relationships/{pid}/decision",
        json={
            "revision_id": before["revision_id"],
            "expected_decision_version": before["decision_version"],
            "request_id": "ext05-" + action,
            "action": action,
        },
    )
    assert decision.status_code == 200, decision.text
    assert r.client.post(f"{path}/process", json={"kind": "extraction"}).status_code == 202
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    repeated = r.client.post("/api/v1/relationships/infer", json={"document_id": doc["id"]})
    assert repeated.status_code == 200, repeated.text
    assert pid in repeated.json()["relationship_ids"]
    after = r.client.get(f"/api/v1/relationships/{pid}").json()
    assert after["status"] == ("confirmed" if action == "confirm" else "rejected")
    assert after["reviewed_revision_id"] == before["revision_id"]
    assert after["revision"] == 2 and after["current"]
    history = r.client.get(after["history_url"]).json()
    assert history["decision_total"] == 1 and history["revision_total"] == 2
    assert history["revisions"][0]["result"] == before["result"]


@pytest.mark.usefixtures("legacy_extraction")
def test_ext05_source_records_feed_persisted_relationship_engine(r):
    from genealogy_api.processing import HandlerResult

    doc, ctx = start(r, 2)
    texts = [
        "Запись №1. Рождение\nРодившийся: Николай\nОтец: Иван Петрович Сидоров\nМать: Анна Ивановна Орлова",
        "Запись №2. Брак\nЖених: Иван Петрович Сидоров\nНевеста: Мария Павловна Белова\nДата брака: 1860 года",
    ]
    for pid, page_text in zip(ctx.page_ids, texts, strict=True):
        run(r.results.publish(ctx, pid, "recognition", make_payload(r, ctx, pid, text=page_text)))
    assert run(
        r.service.finish(
            ctx.job_id,
            ctx.execution_token,
            result=HandlerResult(completed=True, stage="recognition"),
        )
    )
    path = f"/api/v1/documents/{doc['id']}"
    assert r.client.post(f"{path}/process", json={"kind": "extraction"}).status_code == 202
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    output = r.client.post("/api/v1/relationships/infer", json={"document_id": doc["id"]})
    assert output.status_code == 200, output.text
    details = [
        r.client.get(f"/api/v1/relationships/{rid}").json()
        for rid in output.json()["relationship_ids"]
    ]
    assert sorted(d["type"] for d in details) == ["parent", "parent", "spouse"]
    for detail in details:
        assert detail["status"] == "proposed" and detail["current"]
        assert all(
            ref["document_id"] == doc["id"] and ref["page_id"] in ctx.page_ids
            for ref in detail["source_refs"]
        )
        assert all(
            ref["input_version_id"] and ref["quote"] and ref["fact_ids"]
            for ref in detail["source_refs"]
        )
    artifacts = r.client.get(f"{path}/results?limit=100").json()["artifacts"]
    mentions = [
        m for a in artifacts if a["kind"] == "extraction" for m in a["payload"]["data"]["mentions"]
    ]
    assert len(mentions) == 5 and all(m["person_id"] is None for m in mentions)
    state = r.client.get(f"{path}/structured").json()["pages"][0]
    father = next(f for f in state["facts"] if f["predicate"] == "father")
    from test_structured import body

    edited = r.client.post(
        f"{path}/structured/corrections",
        json=body(
            state,
            father["id"],
            operation="fact_value",
            value={"value": None, "precision": "unknown", "original": "Сидор?в"},
        ),
    )
    assert edited.status_code == 201, edited.text
    repeated = r.client.post("/api/v1/relationships/infer", json={"document_id": doc["id"]})
    assert repeated.status_code == 200, repeated.text
    current = [
        r.client.get(f"/api/v1/relationships/{rid}").json()
        for rid in repeated.json()["relationship_ids"]
    ]
    assert sorted(d["type"] for d in current) == ["parent", "spouse"]
