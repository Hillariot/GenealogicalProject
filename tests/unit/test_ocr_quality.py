"""B-06.1: artificial inputs only; no GPU, models, network or historical approvals."""

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("jiwer")
pytest.importorskip("cv2")

from devbridge.storage import LocalStorage  # noqa: E402
from experiments.ocr_benchmark import runner  # noqa: E402
from experiments.ocr_benchmark.config import Plan  # noqa: E402
from experiments.ocr_evaluation.errors import classify_errors  # noqa: E402
from experiments.ocr_evaluation.evaluate import CHARACTERS, WORDS, SoftNormalization  # noqa: E402
from tests.ocr_benchmark.benchmark import HumanReview, Sample, reference_digest  # noqa: E402
from tests.unit.test_benchmark_runner import (  # noqa: E402
    REPO,
    change_sample,
    read,
)
from tests.unit.test_benchmark_runner import (
    workspace as workspace,
)


def add_sample(root, image_id, category="newspaper", text="TEST", status="approved"):
    store = LocalStorage(root / "d")
    data = store.read("samples/newspaper/synthetic-runner-001.json")
    data.update(
        image_id=image_id,
        document_type=category,
        regions=[],
        transcript={"status": "draft", "original_text": text},
    )
    sample = Sample.model_validate(data)
    if status == "approved":
        sample.transcript.status = "approved"
        sample.transcript.review = HumanReview(
            reviewer_id="synthetic-test",
            checked_at="2026-12-01T10:00:00+04:00",
            decision="approved",
            content_sha256=reference_digest(sample),
        )
    elif status == "missing_reference":
        sample.transcript.original_text = None
        sample.transcript.status = status
    key = f"samples/{category}/{image_id}.json"
    store.write(key, sample.model_dump(mode="json"))
    manifest = store.read("manifest.json")
    manifest["samples"].append(key)
    store.write("manifest.json", manifest)
    return sample


def saved_result(root, sample, model, text="TEST", failed=False):
    result = (
        runner.empty_result(sample, model, "fixture-v1", "SYNTHETIC_PROVIDER_ERROR")
        if failed
        else runner.smoke_result(sample, text, "fixture-v1")
    )
    result.engine = result.model_id = model
    result.configuration = {"engine_version": "artificial-test-v1"}
    LocalStorage(root).write(
        f"saved/{model}/{sample.image_id}.json", result.model_dump(mode="json")
    )


@pytest.mark.parametrize(
    "reference,hypothesis,category,count",
    [
        ("кот", "кит", "character_substitutions", 1),
        ("кот", "кт", "letter_omissions", 1),
        ("кот дом", "кот", "word_omissions", 1),
        ("кот", "крот", "extra_characters", 1),
        ("кот дом", "кот лишний дом", "extra_words", 1),
        ("а\nб", "а б", "line_breaks_and_hyphenation", 1),
        ("слово", "сло во", "line_breaks_and_hyphenation", 1),
        ("два слова", "дваслова", "line_breaks_and_hyphenation", 1),
        ("ѣ і ѳ ѵ котъ", "е и ф и кот", "prereform_letters", 5),
        ("Ѣ І Ѳ Ѵ КОТЪ", "Е И Ф И КОТ", "prereform_letters", 5),
        ("кот", "котъ", "prereform_letters", 1),
    ],
)
def test_error_categories(reference, hypothesis, category, count):
    analysis = classify_errors(reference, hypothesis, CHARACTERS, WORDS)
    assert analysis["counts"][category] == count
    assert analysis["examples"][category]


def test_hyphenation_is_diagnostic_and_normalization_unchanged():
    analysis = classify_errors("сло-\nво ѣ", "слово е", CHARACTERS, WORDS)
    assert analysis["counts"]["line_breaks_and_hyphenation"] > 0
    assert analysis["counts"]["character_substitutions"] == 1
    assert analysis["counts"]["prereform_letters"] == 1
    assert SoftNormalization().apply("Ѣ і ѳ ѵ котъ\nсло-\nво") == "Ѣ і ѳ ѵ котъ сло- во"
    assert not any(classify_errors("", "", CHARACTERS, WORDS)["counts"].values())


@pytest.mark.parametrize(
    "case", ["draft", "missing", "invalid", "stale", "broken_json", "unreadable", "absent"]
)
def test_bad_reference_does_not_stop_other_pages(workspace, monkeypatch, case):
    root, plan = workspace
    second = add_sample(root, "synthetic-second")
    key = "samples/newspaper/synthetic-runner-001.json"
    store = LocalStorage(root / "d")
    path = root / "d" / key
    if case == "draft":
        change_sample(root, lambda data: None)
    elif case == "missing":
        store.write(
            key,
            {
                **store.read(key),
                "transcript": {"status": "missing_reference", "original_text": None},
            },
        )
    elif case in {"invalid", "stale"}:
        data = store.read(key)
        data["transcript"]["original_text"] = 42 if case == "invalid" else "tampered without review"
        if case == "invalid":
            data["synthetic"] = []  # malformed metadata must remain a per-page skip
        store.write(key, data)
    elif case == "broken_json":
        store.write_bytes(key, b"{broken")
    elif case == "absent":
        path.unlink()
    else:
        original_read = Path.read_bytes

        def denied(p):
            if p == path:
                raise PermissionError("artificial denied reference")
            return original_read(p)

        monkeypatch.setattr(Path, "read_bytes", denied)
    before = path.read_bytes() if path.exists() and case != "unreadable" else None
    predictions = store.read("predictions.json")
    predictions[second.image_id] = {"page": "TEST"}
    store.write("predictions.json", predictions)
    output = runner.run(root, plan, "smoke", "refs")
    report = read(output / "evaluation/report.json")
    assert report["status"] == "EVALUATED"
    for model in report["models"]:
        assert model["summary"]["pages_total"] == 2
        assert model["summary"]["pages_evaluated"] == 1
        assert model["summary"]["pages_skipped"] == 1
    assert all(r["metrics"] is None for r in report["units"] if r["image_id"] != second.image_id)
    if before is not None:
        assert path.read_bytes() == before
    assert "Skip reasons" in (output / "summary.md").read_text(encoding="utf-8")


def test_empty_success_is_scored_and_failure_is_skipped(workspace):
    root, plan = workspace
    original = Sample.model_validate(read(root / "d/samples/newspaper/synthetic-runner-001.json"))
    failed = add_sample(root, "synthetic-failed", "metric_book")
    saved_result(root, original, "model-a", "")
    saved_result(root, failed, "model-a", failed=True)
    plan.saved_results = ["saved/model-a"]
    output = runner.run(root, plan, "evaluate", "empty")
    report = read(output / "evaluation/report.json")
    rows = {r["image_id"]: r for r in report["units"]}
    assert rows[original.image_id]["metrics"]["diplomatic"]["cer"]["rate"] == 1
    assert rows[original.image_id]["metrics"]["diplomatic"]["wer"]["rate"] == 1
    assert rows[original.image_id]["error_analysis"]["counts"]["letter_omissions"] == 4
    assert rows[failed.image_id]["metrics"] is None
    assert rows[failed.image_id]["reasons"] == ["EXECUTION_FAILED"]
    summary = report["models"][0]["summary"]
    assert (
        summary["pages_total"],
        summary["pages_recognized"],
        summary["pages_evaluated"],
        summary["pages_skipped"],
    ) == (2, 1, 1, 1)
    assert "SYNTHETIC_PROVIDER_ERROR" in (output / "summary.md").read_text(encoding="utf-8")


def test_saved_models_compared_only_on_common_approved_pages(workspace):
    root, plan = workspace
    original = Sample.model_validate(read(root / "d/samples/newspaper/synthetic-runner-001.json"))
    metric = add_sample(root, "synthetic-metric", "metric_book")
    revision = add_sample(root, "synthetic-revision", "revision_list")
    exclusive = add_sample(root, "synthetic-exclusive", text="TEST TEST")
    draft = add_sample(root, "synthetic-draft", status="draft")
    for sample in (original, metric, revision, draft):
        saved_result(root, sample, "model-a", "TEST")
        saved_result(root, sample, "model-b", "TAST")
    saved_result(root, exclusive, "model-a", "")
    plan.saved_results = ["saved/model-a", "saved/model-b"]
    output = runner.run(root, plan, "evaluate", "compare")
    report = read(output / "evaluation/report.json")
    pairs = {p["document_type"]: p for p in report["quality_comparisons"]}
    assert len(pairs["__all__"]["shared_units"]) == 3
    assert pairs["__all__"]["same_evaluated_units"] is False
    assert sorted(pairs["__all__"]["evaluated_units"]) == [3, 4]
    for category in ("newspaper", "metric_book", "revision_list"):
        pair = pairs[category]
        assert len(pair["shared_units"]) == 1
        assert sorted(s["metrics"]["diplomatic"]["cer"]["rate"] for s in pair["scores"]) == [
            0,
            0.25,
        ]
    text = (output / "summary.md").read_text(encoding="utf-8")
    assert "Coverage differs" in text and "reference → OCR" in text
    assert report["execution_kind"] == "SAVED_RESULTS_NO_INFERENCE"
    assert not (output / "prepared").exists()


@pytest.mark.parametrize("case", ["unapproved", "empty_reference", "disjoint", "corrupt_result"])
def test_unavailable_metrics_are_not_zero(workspace, case):
    root, plan = workspace
    if case == "unapproved":
        change_sample(root, lambda data: None)
    elif case == "empty_reference":
        change_sample(root, lambda data: data["transcript"].update(original_text=""), approve=True)
    original = Sample.model_validate(read(root / "d/samples/newspaper/synthetic-runner-001.json"))
    saved_result(root, original, "model-a")
    plan.saved_results = ["saved/model-a"]
    if case == "disjoint":
        second = add_sample(root, "synthetic-disjoint")
        saved_result(root, second, "model-b")
        plan.saved_results.append("saved/model-b")
    elif case == "corrupt_result":
        LocalStorage(root).write_bytes("saved/model-a/bad.json", b"{bad")
    output = runner.run(root, plan, "evaluate", "unavailable")
    report = read(output / "evaluation/report.json")
    if case == "unapproved":
        assert report["status"] == "NOT_EVALUATED"
        assert report["models"][0]["summary"]["metrics"] is None
    elif case == "empty_reference":
        assert report["models"][0]["summary"]["metrics"]["diplomatic"]["cer"]["rate"] is None
    elif case == "disjoint":
        pair = report["quality_comparisons"][0]
        assert not pair["shared_units"]
        assert all(score["metrics"] is None for score in pair["scores"])
    else:
        assert report["input_errors"] and report["status"] == "EVALUATED"


def test_native_multi_model_inference_and_re_evaluation(workspace, monkeypatch):
    root, plan = workspace
    second = plan.models[0].model_copy(deep=True)
    second.name = "model-b"
    plan.models.append(second)

    def fake(sample, dataset, config, weights):
        raw = runner.smoke_result(sample, "TAST", "fixture-v1")
        raw.engine = raw.model_id = "synthetic-mock"
        return raw

    monkeypatch.setattr(runner, "run_ocr", fake)
    output = runner.run(root, plan, "inference", "native")
    report = read(output / "evaluation/report.json")
    assert len(report["models"]) == 4  # two models, two preparation variants
    assert len(report["quality_comparisons"]) == 24
    monkeypatch.setattr(runner, "run_ocr", lambda *a: pytest.fail("evaluate invoked OCR"))
    plan.input_run = "runs/native"
    # Corrupted approval is unavailable even when valid saved predictions exist.
    key = "samples/newspaper/synthetic-runner-001.json"
    data = LocalStorage(root / "d").read(key)
    data["transcript"]["original_text"] = "stale approval"
    LocalStorage(root / "d").write(key, data)
    reevaluated = runner.run(root, plan, "evaluate", "native-again")
    report = read(reevaluated / "evaluation/report.json")
    assert report["status"] == "NOT_EVALUATED"
    assert all(m["summary"]["pages_total"] == 1 for m in report["models"])


def test_entirely_unavailable_references_and_missing_regions(workspace):
    root, plan = workspace
    LocalStorage(root / "d").write_bytes("samples/newspaper/synthetic-runner-001.json", b"{bad")
    output = runner.run(root, plan, "smoke", "all-bad")
    report = read(output / "evaluation/report.json")
    assert report["status"] == "NOT_EVALUATED"
    assert all(m["summary"]["pages_total"] == 1 for m in report["models"])
    assert all(m["summary"]["metrics"] is None for m in report["models"])
    assert "unavailable" in (output / "summary.md").read_text(encoding="utf-8")
    root2 = root / "region-case"
    import shutil

    shutil.copytree(REPO / "experiments/ocr_benchmark/fixtures", root2 / "d")
    change_sample(root2, lambda data: data.update(regions=[]), approve=True)
    plan.target = plan.evaluation.track = "regions"
    output = runner.run(root2, plan, "smoke", "no-regions")
    report = read(output / "evaluation/report.json")
    assert all(m["summary"]["pages_total"] == 1 for m in report["models"])
    assert all(r["reasons"] == ["NO_REFERENCE_REGIONS"] for r in report["units"])


def test_evaluate_cli_multiple_saved_models(workspace):
    root, plan = workspace
    original = Sample.model_validate(read(root / "d/samples/newspaper/synthetic-runner-001.json"))
    for model in ("model-a", "model-b"):
        saved_result(root, original, model)
    LocalStorage(root).write("plan.json", plan.model_dump(mode="json"))
    args = [
        sys.executable,
        "-m",
        "experiments.ocr_benchmark",
        "--mode",
        "evaluate",
        "--root",
        str(root),
        "--config",
        str(root / "plan.json"),
        "--results",
        "saved/model-a",
        "--results",
        "saved/model-b",
        "--run-id",
        "cli",
    ]
    completed = subprocess.run(
        args, cwd=REPO, capture_output=True, text=True, timeout=30, shell=False
    )
    assert completed.returncode == 0, completed.stderr
    report = read(root / "runs/cli/evaluation/report.json")
    assert len(report["models"]) == 2
    assert (root / "runs/cli/evaluation/report.md").exists()
    with pytest.raises(ValueError):
        Plan.model_validate({**plan.model_dump(mode="json"), "saved_results": ["../escape"]})
    with pytest.raises(ValueError):
        Plan.model_validate(
            {
                **plan.model_dump(mode="json"),
                "saved_results": ["saved/model-a"],
                "input_run": "runs/native",
            }
        )
