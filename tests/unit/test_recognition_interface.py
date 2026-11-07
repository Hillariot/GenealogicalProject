"""Synthetic interface tests only: no engine binary, weight, network, API or database."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from devbridge.storage import LocalStorage
from experiments.ocr_adapters.adapters import MODEL_IDS, EngineConfig
from experiments.recognition_interface.contracts import (
    Profile,
    RecognitionOutcome,
    RecognitionRequest,
    TextCorrection,
)
from experiments.recognition_interface.service import RecognitionService, processing_job_view
from experiments.recognition_interface.storage import LocalRecognitionStore
from tests.ocr_benchmark.benchmark import Result, digest_json

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def setup(tmp_path):
    dataset = tmp_path / "data"
    shutil.copytree(REPO / "experiments/ocr_benchmark/fixtures", dataset)
    request = RecognitionRequest(
        processing_id="processing-one",
        sample_path="samples/newspaper/synthetic-runner-001.json",
        source_ids={"source_id": "src:1", "document_id": "doc-1", "page_id": "page-1"},
        model="primary",
        fallback_model="reserve",
        allow_fallback=True,
    )
    catalog = {
        "primary": Profile(adapter=EngineConfig(engine="tesseract", weights="tesseract")),
        "reserve": Profile(adapter=EngineConfig(engine="paddleocr", weights="paddleocr")),
    }
    return dataset, request, catalog


def result(sample, config, status="success", code=None, text="Тестъ ѣ\r\nІоаннъ", confidence=0):
    return Result(
        schema_version="1.0",
        engine=config.engine,
        model_id=MODEL_IDS[config.engine],
        model_version="sha256:" + "a" * 64,
        image_id=sample.image_id,
        image_sha256=sample.image.sha256,
        synthetic=True,
        recognized_text=None if status == "failed" else text,
        regions=[]
        if status == "failed"
        else [
            {
                "region_id": "line-001",
                "bbox": [2, 2, 60, 25],
                "reading_order": 0,
                "recognized_text": text,
            }
        ],
        runtime={"seconds": 0.01, "includes_model_loading": True},
        device={"kind": "cpu", "name": "cpu"},
        configuration={
            "adapter": config.model_dump(mode="json"),
            "engine_version": "SYNTHETIC mock, not inference",
            "observations": [{"confidence": confidence}],
        },
        status=status,
        errors=[]
        if status == "success"
        else [{"code": code or "RuntimeError", "message": "SYNTHETIC failure"}],
    )


def service_for(setup, outcomes):
    dataset, request, catalog = setup
    calls = []

    def execute(sample, root, config, weights):
        calls.append(config.engine)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return result(sample, config, **outcome)

    return (
        RecognitionService(dataset, dataset / "unused-weights", catalog, executor=execute),
        request,
        calls,
    )


def test_success_keeps_raw_text_metadata_and_no_low_confidence_fallback(setup):
    service, request, calls = service_for(setup, [{"confidence": 0}])
    output = service.recognize(request)
    assert calls == ["tesseract"]
    assert output.status == "completed" and output.quality_status == "NOT_ASSESSED"
    raw = output.attempts[0].result
    assert raw.recognized_text == "Тестъ ѣ\r\nІоаннъ"
    assert raw.regions[0].bbox == (2, 2, 60, 25)
    assert output.source.image.path == "images/synthetic-test.png"
    assert output.source.ids.source_id == "src:1"
    assert raw.model_version == "sha256:" + "a" * 64
    assert output.attempts[0].result_sha256 == digest_json(raw.model_dump(mode="json"))
    Draft202012Validator(RecognitionOutcome.model_json_schema()).validate(
        output.model_dump(mode="json")
    )


@pytest.mark.parametrize(
    "failure",
    [
        {"status": "failed", "code": "timeout"},
        {"status": "failed", "code": "RuntimeError"},
        {"status": "failed", "code": "FileNotFoundError"},
        subprocess.TimeoutExpired(["SYNTHETIC"], 1),
    ],
)
def test_technical_failure_runs_one_explicit_reserve(setup, failure):
    service, request, calls = service_for(setup, [failure, {}])
    output = service.recognize(request)
    assert calls == ["tesseract", "paddleocr"] and output.status == "completed"
    assert len(output.attempts) == 2 and output.attempts[0].result.status == "failed"
    assert output.attempts[0].failure_kind == "technical_failure"
    assert output.selected_attempt_id == output.attempts[1].attempt_id
    assert output.attempts[1].trigger == "fallback_after_technical_failure"


@pytest.mark.parametrize(
    "status,code,kind",
    [
        ("partial", "generation_limit", "partial_output"),
        ("partial", "invalid_transcription_protocol", "partial_output"),
        ("failed", "ValueError", "input_or_contract_failure"),
        ("failed", "UnknownError", "unclassified_failure"),
    ],
)
def test_partial_input_or_unknown_failure_is_not_quality_routing(setup, status, code, kind):
    service, request, calls = service_for(setup, [{"status": status, "code": code}])
    output = service.recognize(request)
    assert len(calls) == 1 and output.attempts[0].failure_kind == kind
    assert output.status != "completed" and output.quality_status == "NOT_ASSESSED"


def test_manual_choice_and_disabled_fallback(setup):
    service, request, calls = service_for(setup, [{}])
    request.model, request.fallback_model = "reserve", "primary"
    assert service.recognize(request).attempts[0].profile == "reserve"
    assert calls == ["paddleocr"]
    service, request, calls = service_for(setup, [{"status": "failed", "code": "timeout"}])
    request.allow_fallback = False
    assert service.recognize(request).status == "failed" and len(calls) == 1


def test_both_failures_retained_without_retry_loop(setup):
    service, request, calls = service_for(
        setup,
        [{"status": "failed", "code": "timeout"}, {"status": "failed", "code": "RuntimeError"}],
    )
    output = service.recognize(request)
    assert output.status == "failed" and len(calls) == 2
    assert [a.result.errors[0].code for a in output.attempts] == ["timeout", "RuntimeError"]


def test_empty_success_is_not_evidence_of_low_quality(setup):
    service, request, calls = service_for(setup, [{"text": ""}])
    output = service.recognize(request)
    assert output.status == "completed" and len(calls) == 1


def test_pin_rejects_selection_without_mutating_original_prediction(setup):
    service, request, calls = service_for(setup, [{}])
    service.catalog["primary"].expected_model_version = "sha256:" + "b" * 64
    output = service.recognize(request)
    assert output.status == "failed" and len(calls) == 1
    attempt = output.attempts[0]
    assert attempt.acceptance_error.code == "MODEL_VERSION_MISMATCH"
    assert attempt.result.status == "success" and attempt.result.recognized_text
    assert attempt.result_sha256 == digest_json(attempt.result.model_dump(mode="json"))


@pytest.mark.parametrize("case", ["other_image", "bad_geometry", "wrong_engine", "wrong_device"])
def test_wrong_adapter_result_cannot_trigger_fallback(setup, case):
    dataset, request, catalog = setup

    def execute(sample, root, config, weights):
        raw = result(sample, config)
        if case == "other_image":
            raw.image_sha256 = "0" * 64
        elif case == "bad_geometry":
            raw.regions[0].bbox = (0, 0, 999, 999)
        elif case == "wrong_engine":
            raw.engine = "easyocr"
        else:
            raw.device.name = "cuda:0"
        return raw

    output = RecognitionService(dataset, dataset, catalog, executor=execute).recognize(request)
    assert len(output.attempts) == 1
    assert (
        output.status == "failed"
        and output.attempts[0].result.errors[0].code == "adapter_contract_violation"
    )


def test_bad_source_and_unknown_profile_fail_before_engine(setup):
    service, request, calls = service_for(setup, [])
    request.model = "unknown"
    with pytest.raises(ValueError, match="Unknown"):
        service.recognize(request)
    request.model = "primary"
    LocalStorage(service.benchmark_root).write_bytes("images/synthetic-test.png", b"corrupted")
    with pytest.raises(ValueError, match="checksum"):
        service.recognize(request)
    assert not calls


def test_corrections_are_separate_immutable_records(setup, tmp_path):
    service, request, _ = service_for(setup, [{}])
    outcome = service.recognize(request)
    store = LocalRecognitionStore(tmp_path / "records")
    directory = store.save(outcome)
    before = (directory / "outcome.json").read_bytes()
    attempt = outcome.attempts[0]
    correction = TextCorrection(
        processing_id=outcome.processing_id,
        correction_id="correction-one",
        attempt_id=attempt.attempt_id,
        based_on_result_sha256=attempt.result_sha256,
        corrected_text="Исправлено вручную",
        editor_id="researcher:1",
        corrected_at="2026-11-03T18:00:00+04:00",
    )
    path = store.add_correction(correction)
    assert (
        json.loads((path / "correction.json").read_text(encoding="utf-8"))["corrected_text"]
        == "Исправлено вручную"
    )
    assert before == (directory / "outcome.json").read_bytes()
    assert (
        store.load(outcome.processing_id).attempts[0].result.recognized_text
        == attempt.result.recognized_text
    )
    with pytest.raises(FileExistsError):
        store.save(outcome)
    with pytest.raises(FileExistsError):
        store.add_correction(correction)
    correction.correction_id, correction.based_on_result_sha256 = "bad", "0" * 64
    with pytest.raises(ValueError, match="exact"):
        store.add_correction(correction)
    loaded = store.load(outcome.processing_id)
    loaded.attempts[0].result.recognized_text = "mutated in memory"
    assert before == (directory / "outcome.json").read_bytes()
    with pytest.raises(ValueError, match="checksum"):
        RecognitionOutcome.model_validate_json(loaded.model_dump_json())


def test_invalid_routing_and_paths_rejected(setup):
    _, request, _ = setup
    data = request.model_dump()
    for update in [
        {"sample_path": "../outside.json"},
        {"processing_id": "../outside"},
        {"fallback_model": "primary"},
        {"fallback_model": None},
        {"model": ""},
    ]:
        with pytest.raises(ValueError):
            RecognitionRequest.model_validate({**data, **update})


@pytest.mark.parametrize("status", ["success", "partial", "failed"])
def test_processing_job_projection_matches_existing_contract(setup, status):
    service, request, _ = service_for(setup, [{"status": status, "code": "ValueError"}])
    outcome = service.recognize(request)
    job = processing_job_view(outcome)
    schema = json.loads(
        (REPO / "examples/genealogy-service/contracts/ProcessingJob.json").read_text(
            encoding="utf-8"
        )
    )["output_schema"]
    Draft202012Validator(schema).validate(job)
    assert job["status"] == ("completed" if status == "success" else "failed")
    assert job["input_ids"] == ["page-1"]
    if status == "partial":
        assert "PARTIAL_RESULT_REQUIRES_REVIEW" in job["error"]


def test_exported_schemas_and_examples_match_runtime_contracts():
    directory = REPO / "experiments/recognition_interface"
    for name, model in [
        ("request", RecognitionRequest),
        ("outcome", RecognitionOutcome),
        ("correction", TextCorrection),
    ]:
        actual = json.loads((directory / f"schemas/{name}.schema.json").read_text(encoding="utf-8"))
        assert actual == {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            **model.model_json_schema(),
        }
        Draft202012Validator.check_schema(actual)
    RecognitionRequest.model_validate_json(
        (directory / "request.example.json").read_text(encoding="utf-8")
    )
    catalog = json.loads((directory / "pilot_catalog.json").read_text(encoding="utf-8"))
    assert all(Profile.model_validate(profile) for profile in catalog.values())


def test_import_does_not_require_optional_ocr_or_http_frameworks():
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import experiments.recognition_interface.service; import experiments.recognition_interface.storage; assert not {'torch','transformers','paddleocr','easyocr','cv2','jiwer','fastapi'} & sys.modules.keys()",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        shell=False,
    )
    assert process.returncode == 0, process.stderr
