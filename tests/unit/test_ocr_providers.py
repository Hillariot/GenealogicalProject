"""Offline provider tests and an opt-in real Windows/Linux CPU scenario."""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from genealogy_ocr import adapters, rapid
from genealogy_ocr.api import OCRService, PageOutcome, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.local import LocalStorage
from genealogy_ocr.result import OCRDocumentResult
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
REQUEST = ROOT / "examples/genealogy-service/services/recognition/examples/page.request.json"


def request_for(model, **overrides):
    request = PageRequest.model_validate_json(REQUEST.read_bytes()).model_dump()
    return PageRequest.model_validate({**request, "model": model, **overrides})


def catalog(executable="tesseract"):
    return {
        "primary": Profile(
            adapter={
                "engine": "tesseract",
                "weights": "tesseract",
                "executable": executable,
            }
        ),
        "rapid": Profile(adapter={"engine": "rapidocr", "weights": "rapidocr"}),
    }


def test_rapidocr_official_api_mapping_and_cpu_only(tmp_path, monkeypatch):
    for name in ("det.onnx", "rec.onnx"):
        (tmp_path / name).write_bytes(b"test placeholder")

    class StubRapidOCR:
        def __init__(self, *, params):
            assert params["Det.model_path"] == str(tmp_path / "det.onnx")
            assert params["Rec.model_path"] == str(tmp_path / "rec.onnx")
            assert params["Rec.engine_type"] == "test-ort"
            assert params["Det.engine_type"] == "test-ort"
            assert not params["EngineConfig.onnxruntime.use_cuda"]
            assert not params["EngineConfig.onnxruntime.use_dml"]

        def __call__(self, image, *, use_det, use_cls, use_rec):
            assert image == "page.png" and use_det and use_rec and not use_cls
            return SimpleNamespace(
                txts=["Іоаннъ", "Казань"],
                boxes=[[[0, 0], [5, 0], [5, 4], [0, 4]], [[0, 4], [5, 4], [5, 8], [0, 8]]],
                scores=[0.0, None],
            )

    monkeypatch.setitem(
        sys.modules,
        "rapidocr",
        SimpleNamespace(RapidOCR=StubRapidOCR, EngineType=SimpleNamespace(ONNXRUNTIME="test-ort")),
    )
    monkeypatch.setattr(rapid.importlib.metadata, "version", lambda name: "test")
    payload = rapid.recognize({"batch_size": 1}, "page.png", tmp_path, tmp_path)
    assert payload["text"] == "Іоаннъ\nКазань"
    assert [item["confidence"] for item in payload["fragments"]] == [0.0, None]
    assert payload["fragments"][0]["polygon"][1] == [5, 0]
    with pytest.raises(ValidationError, match="supports CPU only"):
        adapters.EngineConfig(engine="rapidocr", weights="rapidocr", device="cuda:0")


@pytest.mark.parametrize("failure", ["missing", "timeout"])
def test_rapidocr_failure_retains_page_error_without_inference(tmp_path, monkeypatch, failure):
    weights = tmp_path / "rapidocr"
    weights.mkdir()
    (weights / "det.onnx").write_bytes(b"test placeholder")
    calls = []

    def timeout(*args, **kwargs):
        calls.append(args)
        raise subprocess.TimeoutExpired("rapidocr", 1)

    if failure == "timeout":
        (weights / "rec.onnx").write_bytes(b"test placeholder")
    monkeypatch.setattr(adapters, "python_backend", timeout)
    outcome = OCRService(ROOT, tmp_path, catalog()).recognize_page(request_for("rapid"))
    normalized = outcome.to_ocr_page_result()
    assert normalized.status == "failed" and normalized.recognized_text is None
    assert normalized.errors[0].code == ("timeout" if failure == "timeout" else "FileNotFoundError")
    assert bool(calls) == (failure == "timeout")


def test_real_cpu_providers_and_visible_fallback():
    weights = os.getenv("GENEALOGY_OCR_CPU_WEIGHTS")
    executable = os.getenv("GENEALOGY_OCR_TESSERACT")
    if not weights or not executable:
        pytest.skip(
            "Set GENEALOGY_OCR_CPU_WEIGHTS and GENEALOGY_OCR_TESSERACT for real CPU inference"
        )
    service = OCRService(ROOT, Path(weights), catalog(executable))
    for profile, engine, kind in (
        ("primary", "tesseract", "block"),
        ("rapid", "rapidocr", "line"),
    ):
        outcome = service.recognize_page(request_for(profile))
        assert outcome.status == "completed", outcome.attempts[-1].result.errors
        assert outcome.attempts[-1].result.device.kind == "cpu"
        page = PageOutcome.model_validate_json(outcome.model_dump_json()).to_ocr_page_result()
        assert page.provider == engine and page.provider_version and page.model_version
        assert page.recognized_text and "Кашаевскому" in page.recognized_text
        assert any(fragment.kind == kind and fragment.bbox for fragment in page.fragments)
        assert any(fragment.confidence is not None for fragment in page.fragments)

    broken = OCRService(ROOT, Path(weights), catalog(str(Path(weights) / "missing-tesseract")))
    outcome = broken.recognize_page(
        request_for("primary", allow_fallback=True, fallback_model="rapid")
    )
    assert outcome.status == "completed", outcome.attempts[-1].result.errors
    assert [attempt.result.engine for attempt in outcome.attempts] == ["tesseract", "rapidocr"]
    assert outcome.attempts[0].result.errors[0].code == "FileNotFoundError"
    assert outcome.attempts[1].trigger == "fallback_after_technical_failure"
    assert outcome.to_ocr_page_result().provider == "rapidocr"


def test_normalized_cli_retains_legacy_failure_result(tmp_path):
    store = LocalStorage(tmp_path)
    store.write("catalog.json", {"rapid": catalog()["rapid"].model_dump(mode="json")})
    store.write("request.json", request_for("rapid").model_dump(mode="json"))
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "genealogy_ocr",
            "--normalized",
            "--catalog",
            str(store.path("catalog.json")),
            "--request",
            str(store.path("request.json")),
            "--image-root",
            str(ROOT),
            "--weights-root",
            str(tmp_path),
            "--output",
            str(store.path("output")),
        ],
        shell=False,
        timeout=30,
        capture_output=True,
    )
    assert result.returncode == 2, result.stderr
    original = PageOutcome.model_validate_json(store.path("output/result.json").read_bytes())
    normalized = OCRDocumentResult.model_validate_json(
        store.path("output/ocr-result.json").read_bytes()
    )
    assert original.status == normalized.status == "failed"
    assert normalized.pages == [original.to_ocr_page_result()]
