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


def shipped_catalog():
    import json

    path = ROOT / "examples/genealogy-service/services/recognition/profiles/ocr-02-cpu.json"
    return {
        name: Profile.model_validate(value) for name, value in json.loads(path.read_bytes()).items()
    }


def test_shipped_rapidocr_hash_pin_and_tesseract_are_preserved():
    from genealogy_ocr.data import digest_json

    profiles = shipped_catalog()
    inventory = {
        "det.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
        "rec.onnx": "d804d23767efd82e188f591d77589d213d102a759785436c89ae6afb88721d05",
    }
    assert profiles["rapidocr-cyrillic-cpu"].expected_model_version == "sha256:" + digest_json(
        inventory
    )
    assert profiles["print-cpu-pilot"].adapter.engine == "tesseract"


@pytest.mark.parametrize("filename", ["det.onnx", "rec.onnx"])
@pytest.mark.parametrize("failure", ["missing", "tampered"])
def test_pinned_rapidocr_rejects_models_before_inference(tmp_path, monkeypatch, filename, failure):
    from genealogy_ocr.data import digest_json

    weights = tmp_path / "rapidocr"
    weights.mkdir()
    for name in ("det.onnx", "rec.onnx"):
        (weights / name).write_bytes(b"test placeholder")
    profile = catalog()["rapid"]
    _, inventory = adapters.weight_inventory(profile.adapter, tmp_path)
    profile.expected_model_version = "sha256:" + digest_json(inventory)
    if failure == "missing":
        (weights / filename).unlink()
    else:
        (weights / filename).write_bytes(b"tampered")

    def forbidden(*args, **kwargs):
        pytest.fail("Unverified weights must not reach inference")

    monkeypatch.setattr(adapters, "python_backend", forbidden)
    outcome = OCRService(ROOT, tmp_path, {"rapid": profile}).recognize_page(request_for("rapid"))
    page = outcome.to_ocr_page_result()
    assert page.status == "failed" and page.recognized_text is None
    assert page.errors[0].code == (
        "FileNotFoundError" if failure == "missing" else "MODEL_VERSION_MISMATCH"
    )
    assert outcome.attempts[-1].failure_kind == (
        "technical_failure" if failure == "missing" else "input_or_contract_failure"
    )


def test_rapidocr_image_preparation_and_contract(tmp_path, monkeypatch):
    from genealogy_ocr.data import digest_file, digest_json
    from genealogy_ocr.result import OCRPageResult
    from PIL import Image

    weights = tmp_path / "rapidocr"
    weights.mkdir()
    for name in ("det.onnx", "rec.onnx"):
        (weights / name).write_bytes(b"test placeholder")
    profile = catalog()["rapid"]
    _, inventory = adapters.weight_inventory(profile.adapter, tmp_path)
    profile.expected_model_version = "sha256:" + digest_json(inventory)

    def inference(config, image, model_root, work):
        with Image.open(image) as raster:
            assert raster.format == "PNG" and raster.mode == "RGB"
            assert raster.size == (691, 558)
        assert model_root == weights and image.parent == work
        return {
            "text": "Іоаннъ Казань",
            "fragments": [
                {
                    "text": "Іоаннъ Казань",
                    "polygon": [[1, 2], [100, 2], [100, 20], [1, 20]],
                    "confidence": 0.75,
                }
            ],
            "engine_version": "test",
            "runtime_versions": {"onnxruntime": "test"},
            "device": "cpu",
            "confidence_scale": rapid.CONFIDENCE_SCALE,
        }

    monkeypatch.setattr(adapters, "python_backend", inference)
    request = request_for("rapid")
    outcome = OCRService(ROOT, tmp_path, {"rapid": profile}).recognize_page(request)
    page = OCRPageResult.model_validate_json(outcome.to_ocr_page_result().model_dump_json())
    assert page.status == "completed" and page.provider == "rapidocr"
    assert page.recognized_text == "Іоаннъ Казань"
    assert page.fragments[0].kind == "line" and page.fragments[0].confidence == 0.75
    assert outcome.attempts[0].result.configuration["weights_sha256"] == inventory
    assert digest_file(ROOT / request.image.path) == request.image.sha256


def test_rapidocr_worker_blocks_download_attempts(tmp_path, monkeypatch):
    import socket

    from genealogy_ocr import engine_worker

    store = LocalStorage(tmp_path)
    store.write(
        "request.json",
        {"config": {"engine": "rapidocr"}, "image": "page.png", "weights": str(tmp_path)},
    )
    # Preserve pytest's socket guards when engine_worker installs its own guards.
    for name in ("create_connection",):
        monkeypatch.setattr(socket, name, getattr(socket, name))
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, getattr(socket.socket, name))

    def attempted_download(*args):
        socket.create_connection(("model-download.invalid", 443))

    monkeypatch.setattr(rapid, "recognize", attempted_download)
    monkeypatch.setattr(sys, "argv", ["engine_worker", str(tmp_path)])
    assert engine_worker.main() == 0
    assert "Network is disabled" in store.read("response.json")["error"]


def test_real_rapidocr_cpu_with_shipped_catalog():
    """Explicit local-only smoke test, independent of a Tesseract installation."""
    weights = os.getenv("GENEALOGY_OCR_CPU_WEIGHTS")
    if not weights:
        pytest.skip("Set GENEALOGY_OCR_CPU_WEIGHTS for real RapidOCR CPU inference")
    import onnxruntime

    assert "CPUExecutionProvider" in onnxruntime.get_available_providers()
    request = request_for("rapidocr-cyrillic-cpu")
    outcome = OCRService(ROOT, Path(weights), shipped_catalog()).recognize_page(request)
    assert outcome.status == "completed", outcome.attempts[-1].result.errors
    page = PageOutcome.model_validate_json(outcome.model_dump_json()).to_ocr_page_result()
    assert (
        page.provider == "rapidocr"
        and page.model_version == shipped_catalog()[request.model].expected_model_version
    )
    assert page.recognized_text and "Кашаевскому" in page.recognized_text
    assert page.fragments and all(fragment.kind == "line" for fragment in page.fragments)
    assert outcome.attempts[-1].result.device.kind == "cpu"
