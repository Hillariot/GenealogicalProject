"""EXT-06: existing OCR snapshots/transcriptions, real NLP/storage/API, no model downloads."""

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from genealogy_api.extraction_report import prepare_report
from genealogy_api.models import MatchingMention, MatchingRecord, RelationProposal
from genealogy_api.pipeline import process
from genealogy_api.worker import local_storage, run_delivery
from genealogy_ocr.api import OCRService
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Result
from sqlalchemy import func, select
from test_queue import deliveries, run
from test_relationships import TEXT
from test_results import api as api
from test_results import empty_store as empty_store
from test_results import q as q
from test_results import r as r
from test_results import redis_endpoint as redis_endpoint
from test_results import store as store
from test_structured import body
from test_uploads import upload

ROOT = Path(__file__).resolve().parents[5]
REPLAY = ROOT / "experiments/ocr_evaluation/evidence/ocr-08/newspaper/runs/newspaper-print"


def configure(r, tmp_path, monkeypatch, *, texts=None, failed_ocr_pages=(), extractor=None):
    import genealogy_api.pipeline as pipeline

    catalog = {"replay": {"adapter": {"engine": "tesseract", "weights": "not-executed"}}}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    if extractor is None:
        pytest.importorskip("natasha")
        from genealogy_extraction import person_extractor

        extractor = person_extractor
    monkeypatch.setattr(pipeline, "extraction_provider", lambda settings: extractor())
    settings = r.settings.model_copy(
        update={
            "auto_relationship_inference": True,
            "nlp_extraction_enabled": True,
            "processing_handler": "genealogy_api.pipeline:process",
            "ocr_catalog_path": path,
            "ocr_weights_root": tmp_path,
            "ocr_profile": "replay",
            "max_upload_bytes": 8_000_000,
            "max_image_pixels": 8_000_000,
            "max_image_dimension": 4000,
        }
    )
    r.settings = r.service.settings = r.results.settings = r.app.state.settings = settings
    r.storage = r.service.storage = r.app.state.file_storage = local_storage(settings)
    middleware = r.app.middleware_stack
    while middleware is not None:
        if type(middleware).__name__ == "UploadSizeLimitMiddleware":
            middleware.max_bytes = settings.max_upload_bytes + 65536
        middleware = getattr(middleware, "app", None)

    async def replay(args, work, settings, page, catalog):
        # Only the OCR execution boundary is replayed. The document pipeline,
        # Natasha, morphology, normalization, C-02, database and API are real.
        def executor(sample, root, config, weights):
            if page.page_number in failed_ocr_pages:
                return Result(
                    schema_version="1.0",
                    engine="tesseract",
                    model_id="tesseract/rus",
                    model_version="explicit-failure-fixture",
                    image_id=sample.image_id,
                    image_sha256=sample.image.sha256,
                    synthetic=sample.synthetic,
                    recognized_text=None,
                    regions=[],
                    runtime={"seconds": 0, "includes_model_loading": False},
                    device={"kind": "cpu", "name": "cpu"},
                    configuration={"fixture": True},
                    status="failed",
                    errors=[{"code": "fixture_failure", "message": "Injected failed OCR page"}],
                )
            if texts is None:
                raw = json.loads(
                    (REPLAY / f"newspaper_{page.page_number:02d}.json").read_text(encoding="utf-8")
                )
                raw.update(image_id=sample.image_id, image_sha256=sample.image.sha256)
                return Result.model_validate(raw)
            text = texts[page.page_number - 1]
            return Result(
                schema_version="1.0",
                engine="tesseract",
                model_id="tesseract/rus",
                model_version="explicit-text-fixture-only",
                image_id=sample.image_id,
                image_sha256=sample.image.sha256,
                synthetic=sample.synthetic,
                recognized_text=text,
                regions=[
                    {
                        "region_id": f"line-{index}",
                        "bbox": [0, 0, 8, 8],
                        "recognized_text": line,
                        "reading_order": index,
                    }
                    for index, line in enumerate(text.splitlines())
                    if line
                ],
                runtime={"seconds": 0, "includes_model_loading": False},
                device={"kind": "cpu", "name": "cpu"},
                configuration={"fixture": True},
                status="success",
                errors=[],
            )

        return OCRService(
            work, tmp_path, {"replay": Profile.model_validate(catalog["replay"])}, executor=executor
        ).recognize_page(page)

    monkeypatch.setattr(pipeline, "recognize_page", replay)


def document(r, count=1, *, replay=True, kind="newspaper"):
    first = upload(
        r,
        content=(ROOT / "tests/ocr_benchmark/images/newspaper_01.jpg").read_bytes()
        if replay
        else None,
        filename="scan.jpg" if replay else "scan.png",
        fields={
            "kind": kind,
            "title": "Existing control source",
            "repository": "Архив",
            "fond": "37",
            "inventory": "2",
            "archive_file": "193",
            "archive_sheet": "1 об.",
            "scan_number": "scan-1",
            "source_description": "Дополнительное архивное описание",
            "description": "Описание документа",
        },
    )
    assert first.status_code == 201, first.text
    doc = first.json()
    for number in range(2, count + 1):
        response = upload(
            r,
            content=(ROOT / f"tests/ocr_benchmark/images/newspaper_{number:02d}.jpg").read_bytes()
            if replay
            else None,
            filename="scan.jpg" if replay else "scan.png",
            url=f"/api/v1/documents/{doc['id']}/pages",
            fields={
                "page_number": str(number),
                "archive_sheet": str(number),
                "scan_number": f"scan-{number}",
            },
        )
        assert response.status_code == 201, response.text
    return r.client.get(f"/api/v1/documents/{doc['id']}").json()


def execute(r, doc, kind="integration", *, success=True):
    response = r.client.post(f"/api/v1/documents/{doc['id']}/process", json={"kind": kind})
    assert response.status_code == 202, response.text
    delivery = deliveries(r)[-1]
    errors = []

    async def checked(context):
        try:
            return await process(context)
        except Exception as exc:
            errors.append(str(exc))
            raise

    completed = run(run_delivery(delivery, r.service, checked))
    state = r.client.get(f"/api/v1/jobs/{response.json()['id']}").json()
    assert completed is success, errors or state["attempts"][0].get("failure_code")
    return response.json()["id"], delivery


def artifacts(r, doc):
    return r.client.get(f"/api/v1/documents/{doc['id']}/results?limit=100").json()


def test_existing_newspaper_ocr_replay_automatic_pipeline_and_archive_metadata(
    r, tmp_path, monkeypatch
):
    configure(r, tmp_path, monkeypatch)
    doc = document(r)
    jid, delivery = execute(r, doc)
    assert r.client.get(f"/api/v1/jobs/{jid}").json()["stage"] == "relationships"
    history = artifacts(r, doc)
    assert history["total"] == 2
    extraction = next(a for a in history["artifacts"] if a["kind"] == "extraction")
    data = extraction["payload"]["data"]
    # Names come from the pre-existing approved manual transcription, not predictions.
    reference = (
        (ROOT / "tests/ocr_benchmark/references/newspaper_01.txt")
        .read_text(encoding="utf-8")
        .splitlines()[2:]
    )
    expected = {line.rstrip(".") for line in reference}
    detected = {m["original_text"] for m in data["mentions"]}
    # Integration preserves source occurrences even when NER misses a surname.
    # Full-name accuracy remains a separate measurement against this manual source.
    assert len(detected) == len(expected)
    assert all(any(name in full for full in expected) for name in detected)
    assert len(expected) == 9 and data["locations"]
    assert all(loc["fragment"]["bbox"] for loc in data["locations"])
    archive = extraction["payload"]["source_snapshot"]["archive_description"]
    assert [archive[k] for k in ("repository", "fond", "inventory", "file", "description")] == [
        "Архив",
        "37",
        "2",
        "193",
        "Дополнительное архивное описание",
    ]
    assert extraction["payload"]["page_snapshot"] == {
        "page_number": 1,
        "archive_sheet": "1 об.",
        "scan_number": "scan-1",
        "document_description": "Описание документа",
    }
    state = r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()
    assert state["relationships_status"] == "current"
    assert state["pages"][0]["page"]["archive_sheet"] == "1 об."
    assert state["pages"][0]["page"]["scan_number"] == "scan-1"
    with r.engine.connect() as connection:
        prepared = list(connection.scalars(select(MatchingRecord.prepared)))
        assert len(prepared) == 9
        assert all(row["name"]["key"] and row["name"]["original"] for row in prepared)
    assert not run(run_delivery(delivery, r.service, process))
    assert artifacts(r, doc) == history
    report = prepare_report(
        [history],
        r.client.get("/api/v1/relationships?include_low_confidence=true&include_stale=true").json(),
    )
    assert report["mentions"] == 9 and report["available_pages"] == 1
    assert report["official_75_percent"] == "NOT_EVALUATED" and report["precision"] is None


def test_one_extraction_failure_keeps_other_pages_and_retry_has_no_effective_duplicates(
    r, tmp_path, monkeypatch
):
    import genealogy_api.pipeline as pipeline

    configure(r, tmp_path, monkeypatch)
    doc = document(r, 3)
    original = pipeline.extract_page

    def fail_second(request, previous=None, **kwargs):
        if request.page_number == 2:
            raise RuntimeError("Explicit injected extraction failure")
        return original(request, previous, **kwargs)

    monkeypatch.setattr(pipeline, "extract_page", fail_second)
    jid, _ = execute(r, doc, success=False)
    state = r.client.get(f"/api/v1/jobs/{jid}").json()
    assert (
        state["status"] == "failed" and state["attempts"][0]["failure_code"] == "EXTRACTION_PARTIAL"
    )
    before = artifacts(r, doc)
    extracted = [a for a in before["artifacts"] if a["kind"] == "extraction"]
    assert len(extracted) == 2 and before["total"] == 5
    second = doc["pages"][1]["id"]
    assert second not in {a["page_id"] for a in extracted}
    assert (
        next(
            p
            for p in r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()["pages"]
            if p["page_id"] == second
        )["status"]
        == "not_extracted"
    )
    monkeypatch.setattr(pipeline, "extract_page", original)
    _, delivery = execute(r, doc, "extraction")
    after = artifacts(r, doc)
    # Identical frozen-input extractions on pages 1 and 3 are reused.
    # Only the formerly failed page publishes a new result.
    assert after["total"] == before["total"] + 1
    old_ids = {artifact["id"] for artifact in before["artifacts"]}
    added = [artifact for artifact in after["artifacts"] if artifact["id"] not in old_ids]
    assert len(added) == 1 and added[0]["kind"] == "extraction" and added[0]["page_id"] == second
    for artifact in before["artifacts"]:
        assert (
            r.client.get(f"/api/v1/documents/{doc['id']}/results/{artifact['id']}").json()
            == artifact
        )
    assert not run(run_delivery(delivery, r.service, process))
    assert artifacts(r, doc) == after
    listing = r.client.get("/api/v1/mentions?limit=100").json()
    assert len({item["mention_id"] for item in listing["items"]}) == listing["total"]
    assert prepare_report([after])["available_pages"] == 3


@pytest.mark.parametrize("action", ["confirm", "reject"])
@pytest.mark.parametrize("partial", [False, True])
def test_automatic_fact_recalculation_and_reextraction_keep_manual_decisions(
    r, tmp_path, monkeypatch, action, partial
):
    import genealogy_api.pipeline as pipeline

    # Reuses the earlier explicit relation fixture and EXT-04's source row/age structure.
    child, parent = TEXT.rstrip(".").split(" — сын ")
    source = f"Мужеский пол\nДвор №5\n1. Глава двора: {parent}\n2. Сын главы двора: {child}\nВозраст мужчин ныне (лет)\n1: 50\n2: 20"
    configure(r, tmp_path, monkeypatch, texts=[source, TEXT] if partial else [source])
    doc = document(r, 2 if partial else 1, replay=False, kind="revision_list")
    original = pipeline.extract_page
    if partial:

        def fail_second(request, previous=None, **kwargs):
            if request.page_number == 2:
                raise RuntimeError("Injected page failure")
            return original(request, previous, **kwargs)

        monkeypatch.setattr(pipeline, "extract_page", fail_second)
    _, first_delivery = execute(r, doc, success=not partial)
    monkeypatch.setattr(pipeline, "extract_page", original)
    relation = r.client.get("/api/v1/relationships?include_low_confidence=true").json()["items"][0]
    if partial:
        graph = r.client.get(
            "/api/v1/relationships/graph/snapshot", params={"document_id": doc["id"]}
        )
        assert graph.status_code == 200
        assert relation["id"] in {edge["id"] for edge in graph.json()["items"]}
    assert relation["type"] == "parent"
    response = r.client.post(
        f"/api/v1/relationships/{relation['id']}/decision",
        json={
            "revision_id": relation["revision_id"],
            "expected_decision_version": 0,
            "request_id": "ext06-" + action,
            "action": action,
        },
    )
    assert response.status_code == 200, response.text
    page = r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()["pages"][0]
    age = next(
        f for f in page["facts"] if f["predicate"] == "age" and f["value"]["value"] == "50 лет"
    )
    correction = r.client.post(
        f"/api/v1/documents/{doc['id']}/structured/corrections",
        json=body(
            page,
            age["id"],
            operation="fact_value",
            value={"value": "55 лет", "precision": "exact", "original": "исправлено: 55 лет"},
        ),
    )
    assert correction.status_code == 201, correction.text
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    current = r.client.get(f"/api/v1/relationships/{relation['id']}").json()
    assert current["status"] == ("confirmed" if action == "confirm" else "rejected")
    assert current["reviewed_revision_id"] == relation["revision_id"]
    assert (
        current["revision"] == 2 and correction.json()["id"] in current["result"]["dependency_ids"]
    )
    effective = r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()["pages"][0]
    assert next(f for f in effective["facts"] if f["id"] == age["id"])["value"]["value"] == "50 лет"
    assert (
        next(f for f in effective["review"]["effective_facts"] if f["id"] == age["id"])["value"][
            "value"
        ]
        == "55 лет"
    )
    assert not run(run_delivery(first_delivery, r.service, process))
    if not partial:
        execute(r, doc, "extraction")
    retained = r.client.get(f"/api/v1/relationships/{relation['id']}").json()
    assert (
        retained["status"] == current["status"]
        and retained["reviewed_revision_id"] == relation["revision_id"]
    )
    with r.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(MatchingMention)) == 2
        assert connection.scalar(select(func.count()).select_from(RelationProposal)) == 1
    assert r.client.get("/api/v1/mentions").json()["total"] == 2


def test_correction_while_failed_page_is_running_keeps_the_queued_recalculation(
    r, tmp_path, monkeypatch
):
    import genealogy_api.pipeline as pipeline

    configure(r, tmp_path, monkeypatch, texts=[TEXT])
    doc = document(r, replay=False, kind="metric_book")
    original = pipeline.extract_page
    corrected = []

    def edit_and_fail(request, previous=None, **kwargs):
        base = r.client.get(
            f"/api/v1/documents/{doc['id']}/results/{request.input_version_id}"
        ).json()
        response = r.client.post(
            f"/api/v1/documents/{doc['id']}/results/{base['id']}/corrections",
            json={
                "correction_id": "during-page-failure",
                "based_on_sha256": base["sha256"],
                "text": TEXT,
            },
        )
        assert response.status_code == 201, response.text
        corrected.append(response.json()["id"])
        raise RuntimeError("Injected failure after researcher correction")

    monkeypatch.setattr(pipeline, "extract_page", edit_and_fail)
    execute(r, doc, success=False)
    jobs = r.client.get(f"/api/v1/documents/{doc['id']}/jobs").json()
    # The old failure cannot silently consume a correction's durable rerun intent.
    queued = [job for job in jobs if job["status"] == "queued"]
    assert len(queued) == 1 and queued[0]["kind"] == "extraction"
    monkeypatch.setattr(pipeline, "extract_page", original)
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    data = artifacts(r, doc)
    assert any(
        a["kind"] == "extraction" and a["parent_version_id"] == corrected[0]
        for a in data["artifacts"]
    )


def test_control_report_rejects_incomplete_or_duplicated_exports_and_never_makes_a_reference(
    r, tmp_path, monkeypatch
):
    configure(r, tmp_path, monkeypatch, texts=[TEXT])
    doc = document(r, replay=False, kind="metric_book")
    execute(r, doc)
    full = artifacts(r, doc)
    partial = copy.deepcopy(full)
    partial["artifacts"] = partial["artifacts"][:1]
    with pytest.raises(ValueError, match="Complete artifact export"):
        prepare_report([partial])
    with pytest.raises(ValueError, match="exactly once"):
        prepare_report([full, full])
    report = prepare_report([full])
    assert report["official_75_percent"] == "NOT_EVALUATED"
    assert report["required_reference"]["minimum_distinct_people"] == 50
    assert report["precision"] is None and report["recall"] is None
    assert "reference" not in report and "gold" not in report
    exported = tmp_path / "results-export.json"
    exported.write_text(json.dumps(full, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "control-preparation.json"
    command = [
        sys.executable,
        "-m",
        "genealogy_api.extraction_report",
        "--results",
        str(exported),
        "--output",
        str(output),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, shell=False)
    assert result.returncode == 0, result.stderr
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written["official_75_percent"] == "NOT_EVALUATED"
    assert (
        written["export_files_sha256"][str(exported)]
        == hashlib.sha256(exported.read_bytes()).hexdigest()
    )
    before = exported.read_bytes()
    command[-1] = str(exported)
    assert subprocess.run(command, capture_output=True, timeout=30, shell=False).returncode != 0
    assert exported.read_bytes() == before


@pytest.mark.parametrize("budget", ["pages", "people"])
def test_existing_relationship_budgets_preserve_extraction_and_scope_results(
    r, tmp_path, monkeypatch, budget
):
    import genealogy_api.services.relationships as relationships

    configure(r, tmp_path, monkeypatch, texts=[TEXT, TEXT])
    doc = document(r, 2, replay=False, kind="metric_book")
    if budget == "pages":
        monkeypatch.setattr(relationships, "MAX_PAGES", 1)
    else:
        monkeypatch.setattr(
            relationships,
            "GLOBAL_CONFIG",
            relationships.GLOBAL_CONFIG.model_copy(update={"max_participants": 1}),
        )
    jid, _ = execute(r, doc, success=False)
    state = r.client.get(f"/api/v1/jobs/{jid}").json()
    history = artifacts(r, doc)
    assert history["total"] == 4
    if budget == "pages":
        relations = r.client.get("/api/v1/relationships?include_low_confidence=true").json()[
            "items"
        ]
        assert len(relations) == 2 and all(row["current"] for row in relations)
        assert state["status"] == "failed"
        assert state["relationship_progress"]["reason"] == "pages"
    else:
        assert state["status"] == "failed"
        assert state["attempts"][0]["failure_code"] == "RELATIONSHIPS_PARTIAL"
    assert (
        r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()["relationships_status"]
        == "pending"
    )
    if budget == "pages":
        import genealogy_api.pipeline as pipeline

        monkeypatch.setattr(relationships, "MAX_PAGES", 20)

        def unexpected(*args, **kwargs):
            pytest.fail("A current relationship-only retry must not run extraction or OCR")

        monkeypatch.setattr(pipeline, "extraction_provider", unexpected)
        monkeypatch.setattr(pipeline, "recognize_page", unexpected)
        response = r.client.post(f"/api/v1/jobs/{jid}/retry")
        assert response.status_code == 202, response.text
        assert run(run_delivery(deliveries(r)[-1], r.service, process))
        assert artifacts(r, doc)["total"] == 4
        state = r.client.get(f"/api/v1/jobs/{jid}").json()
        assert state["relationship_progress"]["phase"] == "completed"
        assert state["relationship_progress"]["scope"] == "document"


def test_incomplete_extraction_remains_retry_stage_when_partial_relationships_hit_budget(
    r, tmp_path, monkeypatch
):
    import genealogy_api.pipeline as pipeline
    import genealogy_api.services.relationships as relationships

    configure(r, tmp_path, monkeypatch, texts=[TEXT, TEXT])
    doc = document(r, 2, replay=False, kind="metric_book")
    original = pipeline.extract_page
    original_config = relationships.GLOBAL_CONFIG

    def fail_second(request, previous=None, **kwargs):
        if request.page_number == 2:
            raise RuntimeError("Injected extraction failure")
        return original(request, previous, **kwargs)

    monkeypatch.setattr(pipeline, "extract_page", fail_second)
    monkeypatch.setattr(
        relationships, "GLOBAL_CONFIG", original_config.model_copy(update={"max_participants": 1})
    )
    jid, _ = execute(r, doc, success=False)
    state = r.client.get(f"/api/v1/jobs/{jid}").json()
    assert state["attempts"][0]["failure_code"] == "EXTRACTION_PARTIAL"
    assert state["relationship_progress"]["phase"] == "partial"
    assert state["relationship_progress"]["reason"] == "participants"
    monkeypatch.setattr(pipeline, "extract_page", original)
    monkeypatch.setattr(relationships, "GLOBAL_CONFIG", original_config)
    assert r.client.post(f"/api/v1/jobs/{jid}/retry").status_code == 202
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    graph = r.client.get("/api/v1/relationships/graph/snapshot", params={"document_id": doc["id"]})
    assert graph.status_code == 200 and graph.json()["total"] == 2


def test_ocr_failure_on_other_page_does_not_block_automatic_text_correction(
    r, tmp_path, monkeypatch
):
    configure(r, tmp_path, monkeypatch, texts=[TEXT, TEXT], failed_ocr_pages={2})
    doc = document(r, 2, replay=False, kind="metric_book")
    jid, _ = execute(r, doc, success=False)
    assert (
        r.client.get(f"/api/v1/jobs/{jid}").json()["attempts"][0]["failure_code"] == "OCR_PARTIAL"
    )
    history = artifacts(r, doc)
    first = next(
        a
        for a in history["artifacts"]
        if a["kind"] == "recognition" and a["page_id"] == doc["pages"][0]["id"]
    )
    correction = r.client.post(
        f"/api/v1/documents/{doc['id']}/results/{first['id']}/corrections",
        json={
            "correction_id": "partial-document-text",
            "based_on_sha256": first["sha256"],
            "text": TEXT,
        },
    )
    assert correction.status_code == 201, correction.text
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    after = artifacts(r, doc)
    assert any(
        a["kind"] == "extraction" and a["parent_version_id"] == correction.json()["id"]
        for a in after["artifacts"]
    )
    pages = r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()["pages"]
    assert [p["status"] for p in pages] == ["available", "not_extracted"]


def test_metric_records_birth_marriage_death_and_conflicting_unknown_facts_flow_automatically(
    r, tmp_path, monkeypatch
):
    # Source wording extends the existing EXT-05 metric fixtures; expectations are
    # manually specified, never copied from the extractor's output.
    texts = [
        "Запись №1. Рождение\nРодившийся: Николай\nОтец: Иван Петрович Сидоров\nМать: Анна Ивановна Орлова\nДата рождения: 12 мая 1860 года\nДата рождения: 13 мая 1860 года\nМесто рождения: неизвестно",
        "Запись №2. Брак\nЖених: Иван Петрович Сидоров\nНевеста: Мария Павловна Белова\nДата брака: 1860 года",
        "Запись №3. Смерть\nУмершая: Анна Ивановна Орлова\nДата смерти: около 1900 года\nВозраст умершего (лет): 45",
    ]
    configure(r, tmp_path, monkeypatch, texts=texts)
    doc = document(r, 3, replay=False, kind="metric_book")
    execute(r, doc)
    output = artifacts(r, doc)
    pages = {
        a["payload"]["data"]["request"]["page_number"]: a["payload"]["data"]
        for a in output["artifacts"]
        if a["kind"] == "extraction"
    }
    assert {n: data["records"][0]["record_type"] for n, data in pages.items()} == {
        1: "birth",
        2: "marriage",
        3: "death",
    }
    dates = [f for f in pages[1]["facts"] if f["predicate"] == "birth_date"]
    assert {f["value"]["value"] for f in dates} == {"1860-05-12", "1860-05-13"}
    assert len({f["source_refs"][0]["quote"] for f in dates}) == 2
    unknown = next(f for f in pages[1]["facts"] if f["predicate"] == "birth_place")
    assert unknown["value"]["value"] is None and unknown["value"]["precision"] == "unknown"
    assert (
        next(f for f in pages[3]["facts"] if f["predicate"] == "death_date")["value"]["precision"]
        == "approximate"
    )
    relationships = r.client.get("/api/v1/relationships?include_low_confidence=true").json()[
        "items"
    ]
    assert sorted(row["type"] for row in relationships) == ["parent", "parent", "spouse"]
    assert all(row["status"] == "proposed" for row in relationships)
