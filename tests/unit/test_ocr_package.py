"""Standalone package boundaries. Synthetic test executors are never real OCR evidence."""

import hashlib
import json
import subprocess
import sys

import pytest
from genealogy_ocr.adapters import MODEL_IDS, EngineConfig
from genealogy_ocr.api import DocumentOutcome, DocumentRequest, OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Result
from genealogy_ocr.local import LocalStorage
from genealogy_ocr.storage import LocalRecognitionStore
from PIL import Image
from pydantic import ValidationError


@pytest.fixture
def page(tmp_path):
    Image.new("RGB", (12, 10), "white").save(tmp_path / "scan.png")
    raw = (tmp_path / "scan.png").read_bytes()
    return PageRequest(
        processing_id="processing-1",
        source_ids={"source_id": "source:1", "document_id": "doc:1", "page_id": "page:1"},
        image_id="image-1",
        image={
            "path": "scan.png",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "width": 12,
            "height": 10,
        },
        document_type="newspaper",
        page_number=1,
        source={"description": "Explicit synthetic test source"},
        synthetic=True,
        model="primary",
    )


def synthetic(sample, root, config, weights):
    return Result(
        schema_version="1.0",
        engine=config.engine,
        model_id=MODEL_IDS[config.engine],
        model_version="test-only",
        image_id=sample.image_id,
        image_sha256=sample.image.sha256,
        synthetic=sample.synthetic,
        recognized_text="Тестъ ѣ і",
        regions=[],
        runtime={"seconds": 0, "includes_model_loading": False},
        device={"kind": "cpu", "name": "cpu"},
        configuration={"test_only": True},
        status="success",
        errors=[],
    )


def service(tmp_path, executor=None):
    return OCRService(
        tmp_path,
        tmp_path / "weights",
        {"primary": Profile(adapter=EngineConfig(engine="tesseract", weights="tesseract"))},
        executor=executor,
    )


def test_page_api_without_registered_sample_or_devbridge(page, tmp_path):
    raw = (tmp_path / "scan.png").read_bytes()
    outcome = service(tmp_path, synthetic).recognize_page(page)
    assert outcome.status == "completed"
    assert outcome.source.ids == page.source_ids
    assert outcome.attempts[0].result.image_sha256 == page.image.sha256
    assert (tmp_path / "scan.png").read_bytes() == raw
    assert not (tmp_path / "samples").exists()
    store = LocalRecognitionStore(tmp_path / "outcomes")
    store.save(outcome)
    assert store.load(page.processing_id) == outcome
    with pytest.raises(FileExistsError):
        store.save(outcome)


def test_missing_real_weights_produce_failed_metadata(page, tmp_path):
    outcome = service(tmp_path).recognize_page(page)
    assert outcome.status == "failed"
    attempt = outcome.attempts[0]
    assert attempt.result.status == "failed" and attempt.result.recognized_text is None
    assert attempt.result.errors[0].code == "FileNotFoundError"
    assert attempt.result.model_version == "unavailable" and attempt.result.runtime.seconds >= 0
    assert outcome.source.image.sha256 == page.image.sha256


@pytest.mark.parametrize(
    "second_status,expected",
    [("success", "completed"), ("partial", "partial"), ("failed", "partial")],
)
def test_document_aggregation_and_stable_ids(page, tmp_path, second_status, expected):
    data = page.model_dump()
    data.update(
        processing_id="processing-2",
        page_number=2,
        source_ids={**data["source_ids"], "page_id": "page:2"},
    )
    second = PageRequest.model_validate(data)

    def executor(sample, root, config, weights):
        result = synthetic(sample, root, config, weights)
        if sample.page_number == 2 and second_status != "success":
            payload = result.model_dump()
            payload.update(
                status=second_status,
                recognized_text=None if second_status == "failed" else "Часть",
                errors=[
                    {
                        "code": "partial-output" if second_status == "partial" else "ValueError",
                        "message": "test-only",
                    }
                ],
            )
            result = Result.model_validate(payload)
        return result

    result = service(tmp_path, executor).recognize_document(
        DocumentRequest(document_id="doc:1", pages=[page, second])
    )
    assert result.status == expected and len(result.pages) == 2
    assert [r.source.ids.page_id for r in result.pages] == ["page:1", "page:2"]
    assert result.pages[0].attempts[0].attempt_id != result.pages[1].attempts[0].attempt_id


def test_all_pages_fail_and_aggregate_validation(page, tmp_path):
    result = service(tmp_path).recognize_document(
        DocumentRequest(document_id="doc:1", pages=[page])
    )
    assert result.status == "failed"
    data = result.model_dump()
    data["status"] = "completed"
    with pytest.raises(ValidationError):
        DocumentOutcome.model_validate(data)


def test_invalid_cross_document_and_duplicate_page(page):
    with pytest.raises(ValidationError):
        DocumentRequest(document_id="other", pages=[page])
    with pytest.raises(ValidationError):
        DocumentRequest(document_id="doc:1", pages=[page, page])
    data = page.model_dump()
    data["image"]["path"] = "../escape.png"
    with pytest.raises(ValidationError):
        PageRequest.model_validate(data)


def test_json_storage_atomic_and_traversal(tmp_path):
    store = LocalStorage(tmp_path)
    store.write("results/result.json", {"text": "Ѣъ"})
    assert store.read("results/result.json") == {"text": "Ѣъ"}
    assert not list(tmp_path.rglob("*.tmp"))
    with pytest.raises(ValueError):
        store.write("../escape.json", {})


def test_installed_runtime_does_not_import_devbridge_tests_or_optional_models(tmp_path):
    code = """import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
 def find_spec(self, fullname, path=None, target=None):
  if fullname.split('.')[0] in {'devbridge','tests','experiments'}: raise AssertionError(fullname)
sys.meta_path.insert(0,Block())
import genealogy_ocr.api, genealogy_ocr.adapters, genealogy_ocr.engine_worker, genealogy_ocr.storage
assert not {'torch','paddle','paddleocr','easyocr','transformers','cv2','jiwer'} & sys.modules.keys()
print('standalone-import-ok')
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "standalone-import-ok" in result.stdout


def test_installed_cli_missing_models_retains_failure_and_refuses_overwrite(page, tmp_path):
    LocalStorage(tmp_path).write("request.json", page.model_dump(mode="json"))
    LocalStorage(tmp_path).write(
        "catalog.json", {"primary": {"adapter": {"engine": "tesseract", "weights": "missing"}}}
    )
    args = [
        sys.executable,
        "-I",
        "-m",
        "genealogy_ocr",
        "--request",
        str(tmp_path / "request.json"),
        "--catalog",
        str(tmp_path / "catalog.json"),
        "--image-root",
        str(tmp_path),
        "--weights-root",
        str(tmp_path / "weights"),
        "--output",
        str(tmp_path / "run"),
    ]
    first = subprocess.run(
        args, cwd=tmp_path, capture_output=True, text=True, shell=False, timeout=30
    )
    assert first.returncode == 2, first.stderr
    result = json.loads((tmp_path / "run/result.json").read_text(encoding="utf-8"))
    assert (
        result["status"] == "failed" and result["attempts"][0]["result"]["recognized_text"] is None
    )
    before = (tmp_path / "run/result.json").read_bytes()
    second = subprocess.run(
        args, cwd=tmp_path, capture_output=True, text=True, shell=False, timeout=30
    )
    assert second.returncode == 1 and (tmp_path / "run/result.json").read_bytes() == before
