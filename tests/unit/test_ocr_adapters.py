"""Mocked official APIs and subprocesses; never model inference or OCR accuracy."""

import io
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from jsonschema import Draft202012Validator

from devbridge.storage import LocalStorage
from experiments.ocr_adapters import adapters, worker
from experiments.ocr_adapters.adapters import EngineConfig, run_ocr
from experiments.ocr_adapters.cli import RunConfig, run_dataset
from tests.ocr_benchmark.benchmark import Result, Sample, digest_file, validate_dataset


@pytest.fixture
def registered(tmp_path, monkeypatch):
    monkeypatch.setattr(adapters.tempfile, "tempdir", str(tmp_path))
    Image = pytest.importorskip("PIL.Image")
    stream = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(stream, format="PNG")
    store = LocalStorage(tmp_path)
    store.write_bytes("images/synthetic.png", stream.getvalue())
    missing = {"status": "missing_reference", "original_text": None}
    data = {
        "schema_version": "1.0",
        "image_id": "synthetic-adapter-test",
        "synthetic": True,
        "document_type": "newspaper",
        "page_number": 1,
        "image": {
            "path": "images/synthetic.png",
            "sha256": digest_file(tmp_path / "images/synthetic.png"),
            "width": 40,
            "height": 30,
        },
        "source": {"description": "SYNTHETIC interface fixture; not historical OCR"},
        "language": "ru",
        "script": "printed",
        "orthography": "prereform",
        "quality": {"assessment": "good"},
        "transcript": missing,
        "regions": [],
    }
    sample = Sample.model_validate(data)
    store.write("samples/newspaper/synthetic-adapter-test.json", sample.model_dump(mode="json"))
    for file in [
        "tesseract/rus.traineddata",
        "easyocr/craft_mlt_25k.pth",
        "easyocr/cyrillic_g2.pth",
    ]:
        store.write_bytes("weights/" + file, b"SYNTHETIC stub weights; not executable OCR")
    for folder, model in [
        ("detector", "PP-OCRv5_mobile_det"),
        ("recognizer", "cyrillic_PP-OCRv5_mobile_rec"),
    ]:
        store.write(f"weights/paddleocr/{folder}/inference.yml", {"Global": {"model_name": model}})
        store.write_bytes(f"weights/paddleocr/{folder}/inference.json", b"{}")
        store.write_bytes(f"weights/paddleocr/{folder}/inference.pdiparams", b"SYNTHETIC")
    return sample, tmp_path


def payload(confidence=0.8, bbox=None, polygon=None):
    return {
        "text": "Тестъ",
        "engine_version": "stub-version-no-inference",
        "device": "cpu",
        "confidence_scale": "stub scale",
        "fragments": [
            {"text": "Тестъ", "confidence": confidence, "bbox": bbox, "polygon": polygon}
        ],
    }


def assert_canonical(result):
    schema_path = Path(__file__).parents[1] / "ocr_benchmark/schemas/result.schema.json"
    Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8"))).validate(
        result.model_dump(mode="json")
    )
    assert isinstance(result, Result)


def test_import_does_not_import_engines_or_download():
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import experiments.ocr_adapters.adapters; import experiments.ocr_adapters.worker; assert not {'easyocr','paddleocr','torch','paddle'} & sys.modules.keys()",
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert process.returncode == 0, process.stderr


def test_tesseract_cli_uses_russian_and_keeps_native_values(registered, monkeypatch):
    sample, root = registered
    executable = root / "stub-executable"
    LocalStorage(root).write_bytes(executable.name, b"SYNTHETIC executable placeholder")
    monkeypatch.setattr(adapters.shutil, "which", lambda value: str(executable))
    commands = []

    def execute(args, **kwargs):
        commands.append(args)
        assert kwargs["timeout"] > 0 and not kwargs.get("shell", False)
        if "--version" in args:
            return subprocess.CompletedProcess(args, 0, "tesseract stub-version\n", "")
        assert args[args.index("-l") + 1] == "rus"
        base = Path(args[2])
        LocalStorage(base.parent).write_text(base.name + ".txt", "Тестъ старый\n")
        LocalStorage(base.parent).write_text(
            base.name + ".tsv",
            "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "1\t1\t0\t0\t0\t0\t0\t40\t30\t-1\t\n"
            "3\t1\t1\t0\t0\t1\t2\t30\t10\t-1\t\n"
            "4\t1\t1\t1\t1\t1\t2\t26\t5\t-1\t\n"
            "5\t1\t1\t1\t1\t1\t2\t10\t5\t0\tТестъ\n"
            '5\t1\t1\t1\t1\t15\t2\t12\t5\t-1\t"старый"\n',
        )
        return subprocess.CompletedProcess(args, 0, "", "stub diagnostics")

    monkeypatch.setattr(adapters.subprocess, "run", execute)
    result = run_ocr(
        sample, root, EngineConfig(engine="tesseract", weights="tesseract"), root / "weights"
    )
    assert_canonical(result)
    assert result.status == "success" and result.recognized_text == "Тестъ старый\n"
    assert result.regions[0].bbox == (1, 2, 11, 7)
    assert result.regions[1].recognized_text == '"старый"'
    assert [r.reading_order for r in result.regions] == [0, 1]
    assert [o["confidence"] for o in result.configuration["observations"]] == [0.0, None]
    assert result.configuration["text_layout"] == [
        {"kind": "block", "text": 'Тестъ "старый"', "bbox": [1, 2, 31, 12]},
        {"kind": "line", "text": 'Тестъ "старый"', "bbox": [1, 2, 27, 7]},
    ]
    assert result.model_version.startswith("sha256:") and len(commands) == 2


@pytest.mark.parametrize("engine", ["paddleocr", "easyocr"])
def test_common_interface_preserves_missing_confidence_and_geometry(
    registered, monkeypatch, engine
):
    sample, root = registered
    monkeypatch.setattr(adapters, "python_backend", lambda *args: payload(confidence=None))
    result = run_ocr(sample, root, EngineConfig(engine=engine, weights=engine), root / "weights")
    assert_canonical(result)
    assert result.status == "success" and result.recognized_text == "Тестъ"
    assert result.regions == []
    assert result.configuration["observations"][0]["confidence"] is None
    assert result.configuration["observations"][0]["region_id"] is None


def test_polygon_envelope_preserves_native_polygon(registered, monkeypatch):
    sample, root = registered
    polygon = [[1.2, 2.1], [12.8, 2.1], [12.8, 8.9], [1.2, 8.9]]
    monkeypatch.setattr(adapters, "python_backend", lambda *args: payload(polygon=polygon))
    result = run_ocr(
        sample, root, EngineConfig(engine="easyocr", weights="easyocr"), root / "weights"
    )
    assert result.regions[0].bbox == (1, 2, 13, 9)
    assert result.configuration["observations"][0]["polygon"] == polygon


def test_invalid_geometry_is_partial_not_fabricated(registered, monkeypatch):
    sample, root = registered
    monkeypatch.setattr(adapters, "python_backend", lambda *args: payload(bbox=[0, 0, 999, 999]))
    result = run_ocr(
        sample, root, EngineConfig(engine="easyocr", weights="easyocr"), root / "weights"
    )
    assert result.status == "partial" and result.regions == []
    assert result.recognized_text == "Тестъ" and result.errors[0].code == "invalid_native_geometry"
    assert_canonical(result)


@pytest.mark.parametrize(
    "exception", [RuntimeError("stub crash"), subprocess.TimeoutExpired("stub", 0.1)]
)
def test_engine_failure_and_timeout_use_existing_result(registered, monkeypatch, exception):
    sample, root = registered

    def fail(*args):
        raise exception

    monkeypatch.setattr(adapters, "python_backend", fail)
    result = run_ocr(
        sample, root, EngineConfig(engine="easyocr", weights="easyocr"), root / "weights"
    )
    assert_canonical(result)
    assert result.status == "failed" and result.recognized_text is None and result.regions == []
    assert result.errors and result.runtime.includes_model_loading


def test_real_worker_timeout_kills_stub_process(registered, monkeypatch):
    sample, root = registered
    original_run = subprocess.run

    def sleeping_worker(args, **kwargs):
        return original_run([sys.executable, "-c", "import time; time.sleep(10)"], **kwargs)

    monkeypatch.setattr(adapters.subprocess, "run", sleeping_worker)
    started = time.monotonic()
    result = run_ocr(
        sample,
        root,
        EngineConfig(engine="easyocr", weights="easyocr", timeout_seconds=0.1),
        root / "weights",
    )
    assert result.status == "failed" and result.errors[0].code == "timeout"
    assert time.monotonic() - started < 5


def test_missing_weights_fail_before_worker(registered, monkeypatch):
    sample, root = registered
    backend = Mock()
    monkeypatch.setattr(adapters, "python_backend", backend)
    result = run_ocr(
        sample, root, EngineConfig(engine="easyocr", weights="absent"), root / "weights"
    )
    assert result.status == "failed" and result.model_version == "unavailable"
    backend.assert_not_called()


def test_easyocr_official_api_is_explicitly_cpu_and_offline(tmp_path, monkeypatch):
    reader = Mock()
    reader.readtext.return_value = [([[1, 1], [5, 1], [5, 6], [1, 6]], "Тестъ", 0.7)]
    constructor = Mock(return_value=reader)
    torch = SimpleNamespace(
        __version__="stub-torch", cuda=SimpleNamespace(is_available=lambda: False)
    )
    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=constructor))
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setattr(worker.importlib.metadata, "version", lambda name: "stub-package-version")
    config = EngineConfig(engine="easyocr", weights="easyocr").model_dump(mode="json")
    result = worker.easyocr(config, "synthetic.png", tmp_path, tmp_path)
    assert constructor.call_args.kwargs["gpu"] is False
    assert constructor.call_args.kwargs["download_enabled"] is False
    assert constructor.call_args.kwargs["recog_network"] == "cyrillic_g2"
    assert constructor.call_args.args == (["ru"],)
    assert result["fragments"][0]["confidence"] == 0.7
    assert reader.readtext.call_args.kwargs["paragraph"] is False
    config["device"] = "cuda:0"
    with pytest.raises(RuntimeError, match="GPU"):
        worker.easyocr(config, "synthetic.png", tmp_path, tmp_path)


def test_paddle_official_api_uses_local_cyrillic_models(tmp_path, monkeypatch):
    pipeline = Mock()
    pipeline.predict.return_value = [
        SimpleNamespace(
            json={"res": {"rec_texts": ["Тестъ"], "rec_polys": [[[1, 1], [5, 1], [5, 6], [1, 6]]]}}
        )
    ]
    constructor = Mock(return_value=pipeline)
    paddle = SimpleNamespace(__version__="stub-paddle", is_compiled_with_cuda=lambda: False)
    monkeypatch.setitem(sys.modules, "paddle", paddle)
    monkeypatch.setitem(sys.modules, "paddleocr", SimpleNamespace(PaddleOCR=constructor))
    monkeypatch.setattr(worker.importlib.metadata, "version", lambda name: "stub-package-version")
    config = EngineConfig(engine="paddleocr", weights="paddleocr").model_dump(mode="json")
    result = worker.paddleocr(config, "synthetic.png", tmp_path, tmp_path)
    args = constructor.call_args.kwargs
    assert args["device"] == "cpu" and args["use_doc_unwarping"] is False
    assert (
        args["use_doc_orientation_classify"] is False and args["use_textline_orientation"] is False
    )
    assert args["text_recognition_model_name"] == "cyrillic_PP-OCRv5_mobile_rec"
    assert args["text_recognition_model_dir"] == str(tmp_path / "recognizer")
    assert result["fragments"][0]["confidence"] is None
    config["device"] = "cuda:0"
    with pytest.raises(RuntimeError, match="GPU"):
        worker.paddleocr(config, "synthetic.png", tmp_path, tmp_path)


def test_cli_batch_continues_and_outputs_canonical_files(registered, monkeypatch):
    sample, root = registered
    monkeypatch.setattr(adapters, "python_backend", lambda *args: payload(bbox=[1, 1, 8, 9]))
    config = RunConfig(
        engines=[
            EngineConfig(engine="easyocr", weights="easyocr"),
            EngineConfig(engine="paddleocr", weights="absent"),
        ]
    )
    output = root / "runs" / "local-stub-run"
    results = run_dataset(root, root / "weights", output, config)
    assert [r.status for r in results] == ["success", "failed"]
    assert validate_dataset(root)["results"] == 2
    assert_canonical(
        Result.model_validate_json(
            (output / f"easyocr-{sample.image_id}.json").read_text(encoding="utf-8")
        )
    )
    with pytest.raises(FileExistsError):
        run_dataset(root, root / "weights", output, config)


def test_config_and_weights_cannot_escape_root():
    with pytest.raises(ValueError):
        EngineConfig(engine="easyocr", weights="../outside")
    with pytest.raises(ValueError):
        EngineConfig(engine="tesseract", weights="tess", device="cuda:0")
    with pytest.raises(ValueError):
        EngineConfig(engine="paddleocr", weights="paddle", timeout_seconds=0)
    with pytest.raises(ValueError):
        EngineConfig(engine="tesseract", weights="tesseract", psm=12)


def test_python_worker_transport_is_offline_and_uses_response_file(registered, monkeypatch):
    sample, root = registered

    def execute(args, **kwargs):
        assert kwargs["timeout"] > 0 and not kwargs.get("shell", False)
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        assert kwargs["env"]["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] == "True"
        store = LocalStorage(Path(args[-1]))
        request = store.read("request.json")
        assert request["config"]["device"] == "cpu"
        assert Path(request["image"]).is_file()
        store.write("response.json", payload(bbox=[1, 1, 9, 9]))
        return subprocess.CompletedProcess(
            args, 0, "framework banner is not a JSON response", "stub diagnostics"
        )

    monkeypatch.setattr(adapters.subprocess, "run", execute)
    result = run_ocr(
        sample, root, EngineConfig(engine="easyocr", weights="easyocr"), root / "weights"
    )
    assert result.status == "success" and result.configuration["diagnostics"] == "stub diagnostics"
    assert_canonical(result)


def test_cli_subprocess_reports_failures_without_models(registered):
    sample, root = registered
    output = root / "runs" / "local-missing-weights"
    LocalStorage(root).write(
        "cli-config.json",
        {
            "engines": [
                {"engine": engine, "weights": "not-prepared"}
                for engine in ["tesseract", "paddleocr", "easyocr"]
            ]
        },
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "experiments.ocr_adapters.cli",
            "--benchmark-root",
            str(root),
            "--weights-root",
            str(root / "weights"),
            "--config",
            str(root / "cli-config.json"),
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert completed.returncode == 1, completed.stderr
    assert json.loads(completed.stdout) == {"success": 0, "partial": 0, "failed": 3}
    for path in output.glob("*.json"):
        result = Result.model_validate_json(path.read_text(encoding="utf-8"))
        assert result.recognized_text is None and result.model_version == "unavailable"
        assert_canonical(result)
    assert validate_dataset(root)["results"] == 3


@pytest.mark.parametrize(
    "raw",
    [
        '```json\n{"transcription":"Текстъ"}\n```',
        '{"transcription":"Текстъ","interpretation":"name corrected"}',
        '{"transcription":"a","transcription":"b"}',
        '{"transcription":null}',
        "[]",
        '<think>guess</think>{"transcription":"x"}',
    ],
)
def test_vlm_rejects_interpretation_or_invalid_protocol(raw):
    from experiments.ocr_adapters.generative import parse_transcription

    with pytest.raises(ValueError):
        parse_transcription(raw)


def test_vlm_preserves_diplomatic_text():
    from experiments.ocr_adapters.generative import parse_transcription

    text = "Іоаннъ ѣ ѳ ѵ\n[неразборчиво]"
    assert parse_transcription(json.dumps({"transcription": text})) == text


def test_trocr_rejects_page_scope():
    with pytest.raises(ValueError, match="single-line"):
        EngineConfig(engine="trocr-ru", weights="trocr")


@pytest.mark.parametrize(
    "engine,model_type",
    [
        ("trocr-ru", "vision-encoder-decoder"),
        ("qwen3-vl-2b", "qwen3_vl"),
    ],
)
def test_generative_canonical_result_and_local_snapshot(
    registered, monkeypatch, engine, model_type
):
    sample, root = registered
    store = LocalStorage(root / "weights" / "generative")
    store.write("config.json", {"model_type": model_type})
    store.write("preprocessor_config.json", {})
    store.write_bytes("model.safetensors", b"SYNTHETIC not real weights")
    response = {
        "text": "Тестъ",
        "fragments": [],
        "device": "cpu",
        "engine_version": "stub",
        "raw_response": "raw",
        "errors": [],
    }
    monkeypatch.setattr(adapters, "python_backend", lambda *args: response)
    config = EngineConfig(engine=engine, weights="generative", input_scope="line")
    result = run_ocr(sample, root, config, root / "weights")
    assert_canonical(result)
    assert result.status == "success" and result.regions == []
    assert result.configuration["observations"] == []
    assert "model.safetensors" in result.configuration["weights_sha256"]
    response["errors"] = [{"code": "generation_limit", "message": "truncated"}]
    partial = run_ocr(sample, root, config, root / "weights")
    assert partial.status == "partial" and partial.errors[0].code == "generation_limit"
    store.write("config.json", {"model_type": "other"})
    assert run_ocr(sample, root, config, root / "weights").status == "failed"


@pytest.mark.parametrize(
    "engine,raw,expected_status",
    [
        ("trocr-ru", "Текстъ ѣ", "ok"),
        ("qwen3-vl-2b", '{"transcription":"Іоаннъ"}', "ok"),
        ("qwen3-vl-2b", "Here is a corrected name", "invalid_transcription_protocol"),
    ],
)
def test_transformers_official_api_glue(registered, monkeypatch, engine, raw, expected_status):
    from experiments.ocr_adapters import generative

    sample, root = registered

    class Tensor:
        shape = (1, 2)

        def is_floating_point(self):
            return False

        def to(self, *args, **kwargs):
            return self

    processor = Mock()
    processor.return_value = {"pixel_values": Tensor()}
    processor.apply_chat_template.return_value = {"input_ids": Tensor(), "pixel_values": Tensor()}
    processor.batch_decode.return_value = [raw]
    processor_class = Mock()
    processor_class.from_pretrained.return_value = processor
    model = Mock()
    model.to.return_value = model
    model.generation_config.eos_token_id = 2
    model.generate.return_value = [[10, 11, 22, 2]]
    model_class = Mock()
    model_class.from_pretrained.return_value = model
    context = Mock()
    context.__enter__ = Mock()
    context.__exit__ = Mock(return_value=False)
    torch = SimpleNamespace(
        float32="fp32",
        float16="fp16",
        __version__="stub",
        inference_mode=lambda: context,
        cuda=SimpleNamespace(is_available=lambda: False),
    )
    transformers = SimpleNamespace(
        AutoProcessor=processor_class,
        TrOCRProcessor=processor_class,
        VisionEncoderDecoderModel=model_class,
        Qwen3VLForConditionalGeneration=model_class,
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    monkeypatch.setattr(generative.importlib.metadata, "version", lambda name: "stub")
    config = EngineConfig(engine=engine, weights="local", input_scope="line").model_dump()
    result = generative.recognize(config, str(root / sample.image.path), root, root)
    assert result["raw_response"] == raw and result["fragments"] == []
    assert result["device"] == "cpu"
    options = model_class.from_pretrained.call_args.kwargs
    assert options["local_files_only"] and options["use_safetensors"]
    assert options["trust_remote_code"] is False and options["torch_dtype"] == "fp32"
    assert model.generate.call_args.kwargs["do_sample"] is False
    if expected_status == "ok":
        assert not result["errors"]
        assert result["text"] == (raw if engine == "trocr-ru" else "Іоаннъ")
    else:
        assert result["text"] == "" and result["errors"][0]["code"] == expected_status
    config["device"] = "cuda:0"
    with pytest.raises(RuntimeError, match="unavailable"):
        generative.recognize(config, str(root / sample.image.path), root, root)
