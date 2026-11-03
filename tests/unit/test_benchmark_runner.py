"""End-to-end composition on a SYNTHETIC raster; no model weights or network."""

import json
import shutil
import subprocess
import sys
from itertools import chain, repeat
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cv2", reason="Install experiments/ocr_benchmark/requirements.txt")
pytest.importorskip("jiwer", reason="Install experiments/ocr_benchmark/requirements.txt")

from devbridge.storage import LocalStorage  # noqa: E402
from experiments.ocr_benchmark import runner  # noqa: E402
from experiments.ocr_benchmark.config import Plan  # noqa: E402
from tests.ocr_benchmark.benchmark import HumanReview, Result, Sample, reference_digest  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "w"
    shutil.copytree(REPO / "experiments/ocr_benchmark/fixtures", root / "d")
    config = json.loads((REPO / "experiments/ocr_benchmark/smoke.json").read_text(encoding="utf-8"))
    config.update(dataset_root="d", output_root="runs", smoke_predictions="d/predictions.json")
    monkeypatch.setattr(
        runner, "run_ocr", lambda *args: pytest.fail("Smoke/evaluate must not run OCR")
    )
    return root, Plan.model_validate(config)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sample_store(root):
    return LocalStorage(root / "d"), "samples/newspaper/synthetic-runner-001.json"


def change_sample(root, update, approve=False):
    store, key = sample_store(root)
    data = store.read(key)
    for transcript in [data["transcript"], *[r["transcript"] for r in data["regions"]]]:
        transcript.update(status="draft", review=None)
    update(data)
    sample = Sample.model_validate(data)
    if approve:
        for region in [None, *sample.regions]:
            transcript = sample.transcript if region is None else region.transcript
            transcript.status = "approved"
            transcript.review = HumanReview(
                reviewer_id="synthetic-reviewer",
                checked_at="2026-11-03T12:00:00Z",
                decision="approved",
                content_sha256=reference_digest(sample, region),
                notes="SYNTHETIC test assertion",
            )
    store.write(key, sample.model_dump(mode="json"))


def test_full_smoke_and_exports(workspace):
    root, plan = workspace
    source = (root / "d/images/synthetic-test.png").read_bytes()
    output = runner.run(root, plan, "smoke", "smoke-one")
    state = read(output / "run.json")
    assert state["status"] == "success" and state["duration_seconds"] > 0
    assert state["environment"]["git"]["sha"]
    assert state["environment"]["code_sha256"]
    assert len(state["records"]) == 2
    assert source == (root / "d/images/synthetic-test.png").read_bytes()
    assert source == (output / "prepared/synthetic-runner-001/original/page.png").read_bytes()
    report = read(output / "evaluation/report.json")
    assert report["execution_kind"] == "SMOKE_FIXTURE_ONLY"
    assert report["status"] == "EVALUATED"
    assert len(report["models"]) == 2
    for model in report["models"]:
        assert model["cohort"] == "synthetic" and model["engine"] == "synthetic-stub"
        assert model["summary"]["metrics"]["diplomatic"]["cer"]["errors"] == 1
        assert model["summary"]["metrics"]["diplomatic"]["cer"]["rate"] == 0.25
        assert model["by_script"]["handwritten"]["status"] == "NOT_EVALUATED"
        assert model["by_document_type"]["revision_list"]["metrics"] is None
    for name in [
        "summary.md",
        "summary.csv",
        "summary.json",
        "executions.csv",
        "evaluation/units.csv",
        "evaluation/aggregates.csv",
    ]:
        assert (output / name).stat().st_size > 0
    assert "NOT_EVALUATED" in (output / "summary.md").read_text(encoding="utf-8")
    for record in state["records"]:
        derived = read(output / record["derived_sample"])
        assert derived["transcript"]["status"] == "missing_reference"
        assert derived["transcript"]["review"] is None
        raw = Result.model_validate(read(output / record["result_path"]))
        assert raw.image_id.startswith("derived-")


def test_no_overwrite_or_path_escape(workspace):
    root, plan = workspace
    output = runner.run(root, plan, "smoke", "one")
    before = (output / "run.json").read_bytes()
    with pytest.raises(FileExistsError):
        runner.run(root, plan, "smoke", "one")
    assert before == (output / "run.json").read_bytes()
    with pytest.raises(ValueError):
        runner.run(root, plan, "smoke", "../escape")
    with pytest.raises(ValueError):
        Plan.model_validate({**plan.model_dump(), "output_root": "../escape"})


def test_evaluate_reuses_results_with_new_approved_reference(workspace):
    root, plan = workspace
    change_sample(root, lambda data: None)
    source = runner.run(root, plan, "smoke", "before")
    assert read(source / "evaluation/report.json")["status"] == "NOT_EVALUATED"
    change_sample(root, lambda data: None, approve=True)
    plan.input_run = "runs/before"
    output = runner.run(root, plan, "evaluate", "after")
    assert read(output / "evaluation/report.json")["status"] == "EVALUATED"
    assert read(output / "run.json")["source_run_sha256"]
    assert not (output / "prepared").exists()


@pytest.mark.parametrize("mutation", ["result", "image", "region"])
def test_evaluation_detects_corruption_and_region_changes(workspace, mutation):
    root, plan = workspace
    plan.target = "regions"
    plan.evaluation.track = "regions"
    source = runner.run(root, plan, "smoke", "before")
    state = read(source / "run.json")
    record = state["records"][0]
    if mutation == "result":
        store = LocalStorage(source)
        raw = store.read(record["result_path"])
        raw["recognized_text"] = "tampered"
        store.write(record["result_path"], raw)
    elif mutation == "image":
        store = LocalStorage(source)
        derived = store.read(record["derived_sample"])
        store.write_bytes(derived["image"]["path"], b"corrupted raster")
    else:
        change_sample(
            root, lambda data: data["regions"][0].update(bbox=[3, 2, 60, 25]), approve=True
        )
    plan.input_run = "runs/before"
    output = runner.run(root, plan, "evaluate", "after")
    report = read(output / "evaluation/report.json")
    assert report["input_errors"]
    assert read(output / "run.json")["status"] == "partial"
    assert any("INPUT_VALIDATION_FAILED" in row["reasons"] for row in report["units"])


def test_region_crop_comparison_is_explicit(workspace):
    root, plan = workspace
    plan.target = "regions"
    plan.evaluation.track = "regions"
    plan.preparation.variants[1].scale = 2
    output = runner.run(root, plan, "smoke", "regions")
    report = read(output / "evaluation/report.json")
    assert all(r["unit_id"] == "line-001" and r["status"] == "EVALUATED" for r in report["units"])
    assert all(not Result.model_validate(read(p)).regions for p in output.glob("results/**/*.json"))
    views = [Result.model_validate(read(p)) for p in output.glob("comparison/**/*.json")]
    assert len(views) == 2
    assert all(v.regions[0].bbox == (2, 2, 60, 25) for v in views)
    assert all(
        v.configuration["comparison_view"]["geometry_policy"]
        == "manual target ROI, not engine boxes"
        for v in views
    )


def stub_inference(sample, *args):
    raw = runner.smoke_result(sample, "TAST", "sha256:" + "a" * 64)
    raw.engine, raw.model_id = "tesseract", "tesseract/rus"
    raw.configuration = {"engine_version": "SYNTHETIC mock executable, not OCR"}
    return raw


def test_inference_uses_configured_adapter_and_version_pin(workspace, monkeypatch):
    root, plan = workspace
    calls = []

    def fake(sample, dataset, config, weights):
        calls.append(config)
        return stub_inference(sample)

    monkeypatch.setattr(runner, "run_ocr", fake)
    plan.models[0].expected_model_version = "sha256:" + "b" * 64
    output = runner.run(root, plan, "inference", "inference")
    assert len(calls) == 2 and calls[0].device == "cpu"
    assert read(output / "run.json")["status"] == "partial"
    report = read(output / "evaluation/report.json")
    assert report["status"] == "NOT_EVALUATED"
    assert all(
        e["errors"][0]["code"] == "MODEL_VERSION_MISMATCH"
        for m in report["models"]
        for e in m["executions"]
    )


def test_aggregation_uses_total_errors_and_lengths(workspace, monkeypatch):
    root, plan = workspace
    store = LocalStorage(root / "d")
    data = store.read("samples/newspaper/synthetic-runner-001.json")
    data.update(
        image_id="synthetic-runner-002",
        transcript={"status": "draft", "original_text": "TEST TEST"},
        regions=[],
    )
    sample = Sample.model_validate(data)
    sample.transcript.status = "approved"
    sample.transcript.review = HumanReview(
        reviewer_id="synthetic-reviewer",
        checked_at="2026-11-03T12:00:00Z",
        decision="approved",
        content_sha256=reference_digest(sample),
    )
    store.write("samples/newspaper/synthetic-runner-002.json", sample.model_dump(mode="json"))
    store.write(
        "manifest.json",
        {
            "schema_version": "1.0",
            "samples": [
                "samples/newspaper/synthetic-runner-001.json",
                "samples/newspaper/synthetic-runner-002.json",
            ],
        },
    )
    monkeypatch.setattr(runner, "run_ocr", stub_inference)
    output = runner.run(root, plan, "inference", "weighted")
    report = read(output / "evaluation/report.json")
    for model in report["models"]:
        totals = model["summary"]["metrics"]["diplomatic"]["cer"]
        assert totals["reference_length"] == 13  # 4 + 9, not mean of page percentages
        assert totals["rate"] == totals["errors"] / 13


@pytest.mark.parametrize("case", ["checksum", "max_jobs", "legacy_manifest"])
def test_preflight_rejects_invalid_inputs(workspace, case):
    root, plan = workspace
    if case == "checksum":
        LocalStorage(root / "d").write_bytes("images/synthetic-test.png", b"changed")
    elif case == "max_jobs":
        plan.limits.max_jobs = 1
    else:
        LocalStorage(root / "d").write("manifest.json", [{"id": "legacy", "status": "approved"}])
    with pytest.raises(ValueError):
        runner.run(root, plan, "smoke", "invalid")
    assert not (root / "runs/invalid").exists()


def test_real_samples_never_get_fixture_predictions(workspace):
    root, plan = workspace
    change_sample(root, lambda data: data.update(synthetic=False), approve=True)
    with pytest.raises(ValueError, match="forbidden"):
        runner.run(root, plan, "smoke", "real")
    plan.smoke_predictions = None
    output = runner.run(root, plan, "smoke", "real-no-inference")
    report = read(output / "evaluation/report.json")
    assert report["status"] == "NOT_EVALUATED"
    assert all(m["summary"]["metrics"] is None for m in report["models"])


def test_cli_smoke_from_clean_fixture(workspace):
    root, plan = workspace
    LocalStorage(root).write("plan.json", plan.model_dump(mode="json"))
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "experiments.ocr_benchmark",
            "--root",
            str(root),
            "--config",
            str(root / "plan.json"),
            "--run-id",
            "cli-smoke",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        shell=False,
    )
    assert process.returncode == 0, process.stderr
    assert read(root / "runs/cli-smoke/run.json")["status"] == "success"


def test_scheduler_budget_never_starts_models(workspace, monkeypatch):
    root, plan = workspace
    ticks = chain([0], repeat(10000))
    monkeypatch.setattr(runner, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
    output = runner.run(root, plan, "inference", "budget")
    state = read(output / "run.json")
    assert state["status"] == "partial" and len(state["records"]) == 2
    for record in state["records"]:
        raw = Result.model_validate(read(output / record["result_path"]))
        assert raw.status == "failed" and raw.errors[0].code == "RUN_BUDGET_EXHAUSTED"
    assert read(output / "evaluation/report.json")["status"] == "NOT_EVALUATED"


def test_preparation_errors_leave_other_variants_reviewable(workspace):
    root, plan = workspace
    plan.preparation.variants[1].scale = 4
    plan.preparation.max_pixels = 3000
    output = runner.run(root, plan, "smoke", "prep-error")
    state = read(output / "run.json")
    assert state["status"] == "partial" and len(state["records"]) == 1
    assert state["errors"][0]["stage"] == "prepare"
    report = read(output / "evaluation/report.json")
    assert {m["variant"]: m["summary"]["status"] for m in report["models"]} == {
        "original": "EVALUATED",
        "contrast": "NOT_EVALUATED",
    }
