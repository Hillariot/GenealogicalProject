"""Known edit counts and approved-only policy; synthetic references, never OCR models."""

import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("jiwer", reason="Install experiments/ocr_evaluation/requirements.txt")

from devbridge.storage import LocalStorage  # noqa: E402
from experiments.ocr_evaluation import gpu_trial  # noqa: E402
from experiments.ocr_evaluation.evaluate import (  # noqa: E402
    EvaluationConfig,
    SoftNormalization,
    aggregate,
    compare,
    evaluate_dataset,
    export_report,
    score_text,
)
from tests.ocr_benchmark.benchmark import (  # noqa: E402
    HumanReview,
    Result,
    Sample,
    digest_file,
    reference_digest,
)


@pytest.fixture
def sample_factory(tmp_path):
    store = LocalStorage(tmp_path)
    store.write_text(
        "images/synthetic.svg",
        '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="48"><text>SYNTHETIC</text></svg>',
    )

    def make(
        text="котъ", image_id="synthetic-001", category="newspaper", status="approved", regions=None
    ):
        sample = Sample.model_validate(
            {
                "schema_version": "1.0",
                "image_id": image_id,
                "synthetic": True,
                "document_type": category,
                "page_number": 1,
                "image": {
                    "path": "images/synthetic.svg",
                    "sha256": digest_file(tmp_path / "images/synthetic.svg"),
                    "width": 64,
                    "height": 48,
                },
                "source": {"description": "SYNTHETIC scoring test, no historical transcription"},
                "language": "ru",
                "script": "printed",
                "orthography": "prereform",
                "quality": {"assessment": "good"},
                "transcript": {
                    "status": "missing_reference" if status == "missing_reference" else "draft",
                    "original_text": None if status == "missing_reference" else text,
                },
                "regions": regions or [],
            }
        )
        if status in {"reviewed", "approved"}:
            sample.transcript.status = status
            sample.transcript.review = HumanReview(
                reviewer_id="synthetic-reviewer",
                checked_at="2026-11-03T12:00:00+04:00",
                decision=status,
                content_sha256=reference_digest(sample),
                notes="SYNTHETIC assertion; not a real human review",
            )
        for region in sample.regions:
            region.transcript.status = "approved"
            region.transcript.review = HumanReview(
                reviewer_id="synthetic-reviewer",
                checked_at="2026-11-03T12:00:00+04:00",
                decision="approved",
                content_sha256=reference_digest(sample, region),
                notes="SYNTHETIC assertion",
            )
        sample = Sample.model_validate_json(sample.model_dump_json())
        store.write(f"samples/{category}/{image_id}.json", sample.model_dump(mode="json"))
        return sample

    return make


def result_for(
    sample,
    text="котъ",
    regions=None,
    status="success",
    version="synthetic-v1",
    resources=None,
    seconds=1,
):
    return Result(
        schema_version="1.0",
        engine="synthetic-fixture",
        model_id="no-real-model",
        model_version=version,
        image_id=sample.image_id,
        image_sha256=sample.image.sha256,
        synthetic=True,
        recognized_text=None if status == "failed" else text,
        regions=[] if status == "failed" else regions or [],
        runtime={"seconds": seconds, "includes_model_loading": True},
        device={"kind": "cpu", "name": "synthetic fixture"},
        configuration={"engine_version": "synthetic-version", "resources": resources, "seed": 7},
        status=status,
        errors=[]
        if status == "success"
        else [{"code": "SYNTHETIC_FAILURE", "message": "Test-only failure"}],
    )


def write_result(root, result, name="result", run="run"):
    LocalStorage(root).write(f"{run}/{name}.json", result.model_dump(mode="json"))
    return root / run


@pytest.mark.parametrize(
    "hypothesis,key", [("китъ", "substitutions"), ("коъ", "deletions"), ("кротъ", "insertions")]
)
def test_known_character_substitution_deletion_insertion(hypothesis, key):
    metric = score_text("котъ", hypothesis)["cer"]
    assert metric[key] == metric["errors"] == 1
    assert metric["reference_length"] == 4 and metric["rate"] == 0.25


@pytest.mark.parametrize(
    "hypothesis,key", [("a x c", "substitutions"), ("a c", "deletions"), ("a x b c", "insertions")]
)
def test_known_word_substitution_deletion_insertion(hypothesis, key):
    metric = score_text("a b c", hypothesis)["wer"]
    assert metric[key] == metric["errors"] == 1
    assert metric["reference_length"] == 3 and metric["rate"] == pytest.approx(1 / 3)


@pytest.mark.parametrize(
    "original,modern", [("ѣ", "е"), ("і", "и"), ("ѳ", "ф"), ("ѵ", "и"), ("ъ", ""), ("Ѣ", "ѣ")]
)
def test_soft_normalization_preserves_historical_letter_and_case_errors(original, modern):
    normalization = SoftNormalization()
    assert normalization.apply(original) == original
    assert (
        score_text(normalization.apply(original), normalization.apply(modern))["cer"]["errors"] == 1
    )


def test_strict_character_metric_keeps_edges_and_soft_rules_are_switchable(sample_factory):
    text = " \tкотъ\r\n"
    sample = sample_factory(text)
    rows, _ = compare(sample, result_for(sample), EvaluationConfig())
    assert rows[0]["metrics"]["diplomatic"]["cer"]["reference_length"] == len(text)
    assert rows[0]["metrics"]["diplomatic"]["cer"]["errors"] > 0
    assert rows[0]["metrics"]["soft"]["cer"]["rate"] == 0
    off = SoftNormalization(
        unicode_nfc=False, line_endings=False, collapse_whitespace=False, strip_edges=False
    )
    assert off.apply(text) == text
    rows, _ = compare(sample, result_for(sample), EvaluationConfig(normalization=off))
    assert rows[0]["metrics"]["diplomatic"] == rows[0]["metrics"]["soft"]


@pytest.mark.parametrize("status", ["missing_reference", "draft", "reviewed"])
def test_unapproved_never_calls_metric_library(sample_factory, monkeypatch, status):
    sample = sample_factory(status=status)

    def forbidden(*args, **kwargs):
        raise AssertionError("Unapproved references must never be scored")

    monkeypatch.setattr("experiments.ocr_evaluation.evaluate.score_text", forbidden)
    rows, _ = compare(sample, result_for(sample), EvaluationConfig())
    assert rows[0]["status"] == "NOT_EVALUATED" and rows[0]["metrics"] is None
    assert aggregate(rows)["metrics"] is None


def test_stale_approval_is_rejected(sample_factory):
    sample = sample_factory()
    sample.transcript.original_text = "edited without review"
    with pytest.raises(ValueError, match="checksum"):
        compare(sample, result_for(sample), EvaluationConfig())


def region(region_id="line-001", order=0):
    return {
        "region_id": region_id,
        "bbox": [1, 1, 30, 15],
        "reading_order": order,
        "transcript": {"status": "draft", "original_text": "котъ"},
    }


def test_region_requires_explicit_identity_and_correct_geometry_order(sample_factory):
    sample = sample_factory(regions=[region()])
    prediction = {
        "region_id": "fragment-001",
        "bbox": [1, 1, 30, 15],
        "reading_order": 0,
        "recognized_text": "котъ",
    }
    result = result_for(sample, regions=[prediction])
    rows, _ = compare(sample, result, EvaluationConfig(track="regions"))
    assert rows[0]["status"] == "NOT_EVALUATED"
    config = EvaluationConfig(
        track="regions",
        region_matches=[
            {
                "image_id": sample.image_id,
                "reference_region_id": "line-001",
                "prediction_region_id": "fragment-001",
            }
        ],
    )
    rows, _ = compare(sample, result, config)
    assert rows[0]["metrics"]["diplomatic"]["cer"]["rate"] == 0
    for change, reason in [
        ({"bbox": [2, 1, 30, 15]}, "REGION_BOUNDARIES_DIFFER"),
        ({"reading_order": 2}, "READING_ORDER_DIFFERS"),
    ]:
        altered = result_for(sample, regions=[{**prediction, **change}])
        rows, _ = compare(sample, altered, config)
        assert reason in rows[0]["reasons"] and rows[0]["metrics"] is None


def test_page_metrics_flag_layout_limitations(sample_factory):
    sample = sample_factory(regions=[region()])
    rows, _ = compare(sample, result_for(sample), EvaluationConfig())
    assert rows[0]["status"] == "EVALUATED"
    assert "PAGE_SCORE_DOES_NOT_VALIDATE_REGION_LAYOUT" in rows[0]["limitations"]
    assert not aggregate(rows)["comparison_complete"]


def test_extra_predictions_are_not_silently_dropped(sample_factory):
    sample = sample_factory(regions=[region()])
    predictions = [
        {
            "region_id": "line-001",
            "bbox": [1, 1, 30, 15],
            "reading_order": 0,
            "recognized_text": "котъ",
        },
        {
            "region_id": "extra",
            "bbox": [1, 20, 30, 35],
            "reading_order": 1,
            "recognized_text": "extra",
        },
    ]
    rows, layout = compare(
        sample, result_for(sample, regions=predictions), EvaluationConfig(track="regions")
    )
    assert layout["unmatched_predictions"] == ["extra"]
    assert rows[0]["status"] == "EVALUATED" and not aggregate(rows)["comparison_complete"]


def test_empty_approved_reference_counts_insertions_without_fake_rate(sample_factory):
    sample = sample_factory("")
    rows, _ = compare(sample, result_for(sample, "abc"), EvaluationConfig())
    metric = rows[0]["metrics"]["diplomatic"]["cer"]
    assert metric["insertions"] == 3 and metric["rate"] is None
    assert metric["status"] == "UNDEFINED_EMPTY_REFERENCE"
    assert aggregate(rows)["metrics"]["diplomatic"]["cer"]["rate"] is None


def test_micro_aggregation_is_weighted_and_preserves_types_resources(sample_factory, tmp_path):
    long = sample_factory("a" * 9, "synthetic-long", "metric_book")
    short = sample_factory("a", "synthetic-short", "newspaper")
    run = write_result(
        tmp_path,
        result_for(long, "b" * 9, resources={"peak_rss_bytes": 100, "cpu_seconds": 0.5}, seconds=2),
        "long",
    )
    write_result(tmp_path, result_for(short, "a", seconds=1), "short")
    report = evaluate_dataset(tmp_path, [run], EvaluationConfig(include_synthetic=True))
    assert len(report["models"]) == 1
    model = report["models"][0]
    metric = model["summary"]["metrics"]["diplomatic"]["cer"]
    assert metric["rate"] == 0.9 and metric["errors"] == 9 and metric["reference_length"] == 10
    assert model["by_document_type"]["newspaper"]["metrics"]["diplomatic"]["cer"]["rate"] == 0
    assert model["by_document_type"]["metric_book"]["metrics"]["diplomatic"]["cer"]["rate"] == 1
    assert model["runtime_seconds_total"] == 3
    assert model["resources"]["peak_rss_bytes"] == {"value": 100, "measured_results": 1}
    assert model["resources"]["peak_vram_bytes"]["value"] is None


@pytest.mark.parametrize("status", ["failed", "partial"])
def test_failed_or_partial_ocr_is_reported_not_replaced_by_empty_text(
    sample_factory, tmp_path, status
):
    sample = sample_factory()
    run = write_result(tmp_path, result_for(sample, status=status))
    report = evaluate_dataset(tmp_path, [run], EvaluationConfig(include_synthetic=True))
    assert report["status"] == "NOT_EVALUATED"
    model = report["models"][0]
    assert model["summary"]["approved_units_not_evaluated"] == 1
    assert model["summary"]["metrics"] is None and model["executions"][0]["errors"]


def test_duplicate_predictions_and_different_versions_are_never_averaged(sample_factory, tmp_path):
    sample = sample_factory()
    run = write_result(tmp_path, result_for(sample), "first")
    write_result(tmp_path, result_for(sample), "duplicate")
    write_result(tmp_path, result_for(sample, version="synthetic-v2"), "second-version")
    report = evaluate_dataset(tmp_path, [run], EvaluationConfig(include_synthetic=True))
    assert len(report["models"]) == 2
    assert sorted(m["summary"]["status"] for m in report["models"]) == [
        "EVALUATED",
        "NOT_EVALUATED",
    ]
    assert any("DUPLICATE_RESULT" in row["reasons"] for row in report["units"])


def test_default_excludes_synthetic_and_csv_uses_blank_not_zero(sample_factory, tmp_path):
    sample = sample_factory(status="draft")
    run = write_result(tmp_path, result_for(sample))
    assert evaluate_dataset(tmp_path, [run], EvaluationConfig())["status"] == "NOT_EVALUATED"
    report = evaluate_dataset(tmp_path, [run], EvaluationConfig(include_synthetic=True))
    output = tmp_path / "report"
    export_report(report, output)
    saved = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert saved["status"] == "NOT_EVALUATED" and saved["models"][0]["summary"]["metrics"] is None
    with (output / "units.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["diplomatic_cer_rate"] == ""
    with pytest.raises(FileExistsError):
        export_report(report, output)


def test_cli_runs_without_models_and_exports_json_csv(tmp_path):
    root = Path(__file__).resolve().parents[2]
    output = tmp_path / "output"
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "experiments.ocr_evaluation.cli",
            "--benchmark-root",
            str(root / "tests/ocr_benchmark"),
            "--results",
            str(root / "tests/ocr_benchmark/runs/synthetic-fixtures/newspaper-success.json"),
            "--include-synthetic",
            "--output",
            str(output),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "EVALUATED" and report["models"][0]["cohort"] == "synthetic"
    assert {p.name for p in output.iterdir()} == {
        "report.json",
        "units.csv",
        "aggregates.csv",
        "executions.csv",
    }


def test_empty_reference_insertions_contribute_to_nonempty_micro_denominator(sample_factory):
    empty = sample_factory("", "synthetic-empty")
    full = sample_factory("a", "synthetic-full")
    empty_rows, _ = compare(empty, result_for(empty, "bc"), EvaluationConfig())
    full_rows, _ = compare(full, result_for(full, "a"), EvaluationConfig())
    metric = aggregate(empty_rows + full_rows)["metrics"]["diplomatic"]["cer"]
    assert metric["reference_length"] == 1 and metric["errors"] == 2 and metric["rate"] == 2


def test_missing_page_is_counted_in_coverage(sample_factory, tmp_path):
    present = sample_factory(image_id="synthetic-present")
    sample_factory(image_id="synthetic-missing")
    run = write_result(tmp_path, result_for(present))
    report = evaluate_dataset(tmp_path, [run], EvaluationConfig(include_synthetic=True))
    summary = report["models"][0]["summary"]
    assert summary["approved_units"] == 2 and summary["units_evaluated"] == 1
    assert summary["not_evaluated_reasons"] == {"MISSING_RESULT": 1}
    assert not summary["comparison_complete"]
    coverage = summary["operational"]
    assert coverage["pages_saved"] == coverage["pages_with_valid_image_link"] == 1
    assert coverage["pages_expected"] == 2
    assert coverage["page_success_rate"] == coverage["page_retention_rate"] == 0.5


def test_operational_totals_count_partial_and_failed_pages_and_group_page_specific_errors(
    sample_factory, tmp_path
):
    draft = sample_factory(image_id="synthetic-draft", category="metric_book", status="draft")
    failed = sample_factory(image_id="synthetic-failed", category="metric_book", status="draft")
    region = {
        "region_id": "one",
        "bbox": [0, 0, 64, 48],
        "reading_order": 0,
        "recognized_text": "a",
    }
    first = result_for(draft, status="partial", regions=[region])
    second = result_for(failed, status="failed")
    first.configuration["errors"] = [{"region_id": "one"}]
    second.configuration["errors"] = [{"region_id": None}]
    directory = write_result(tmp_path, first, name="partial")
    write_result(tmp_path, second, name="failed")
    report = evaluate_dataset(
        tmp_path,
        [directory],
        EvaluationConfig(include_synthetic=True, document_type="metric_book"),
    )
    assert report["status"] == "NOT_EVALUATED" and not report["paired_comparisons"]
    (summary,) = report["models"]
    counts = summary["by_document_type"]["metric_book"]["operational"]
    assert counts["pages_saved"] == 2 and counts["pages_with_regions"] == 1
    assert counts["pages_partial"] == counts["pages_failed"] == 1
    assert counts["page_success_rate"] == 0 and counts["page_retention_rate"] == 1
    assert counts["processing_errors"] == 2
    assert counts["processing_errors_by_code"] == {"SYNTHETIC_FAILURE": 2}


def test_paired_comparison_uses_shared_approved_units(sample_factory, tmp_path):
    common = sample_factory("a", "synthetic-common")
    one_sided = sample_factory("b", "synthetic-one-sided")
    draft = sample_factory("draft", "synthetic-draft", status="draft")
    first = write_result(tmp_path, result_for(common, "a"), name="common", run="first")
    write_result(tmp_path, result_for(one_sided, "b"), name="only-first", run="first")
    write_result(tmp_path, result_for(draft, "a"), name="draft", run="first")
    second = write_result(tmp_path, result_for(common, "x"), name="common", run="second")
    write_result(tmp_path, result_for(draft, "b"), name="draft", run="second")
    report = evaluate_dataset(tmp_path, [first, second], EvaluationConfig(include_synthetic=True))
    (pair,) = report["paired_comparisons"]
    assert [row["image_id"] for row in pair["shared_units"]] == [common.image_id]
    assert sorted(score["metrics"]["diplomatic"]["cer"]["rate"] for score in pair["scores"]) == [
        0,
        1,
    ]


def test_raster_size_mismatch_fails_closed(sample_factory, tmp_path):
    from PIL import Image

    sample = sample_factory(status="draft")
    scan = tmp_path / "images/scan.png"
    Image.new("RGB", (8, 8)).save(scan)
    sample.image.path = "images/scan.png"
    sample.image.sha256 = digest_file(scan)
    LocalStorage(tmp_path).write(
        f"samples/newspaper/{sample.image_id}.json", sample.model_dump(mode="json")
    )
    directory = write_result(tmp_path, result_for(sample))
    with pytest.raises(ValueError, match="image dimensions mismatch"):
        evaluate_dataset(tmp_path, [directory], EvaluationConfig(include_synthetic=True))


def test_nonfinite_measurement_is_an_input_error_not_json_nan(sample_factory, tmp_path):
    sample = sample_factory()
    run = write_result(tmp_path, result_for(sample, resources={"peak_rss_bytes": float("nan")}))
    report = evaluate_dataset(tmp_path, [run], EvaluationConfig(include_synthetic=True))
    assert report["status"] == "NOT_EVALUATED" and report["input_errors"]
    assert report["models"] == []


def test_gpu_report_groups_pages_and_keeps_failures_separate_from_cer(sample_factory, tmp_path):
    pages = [
        sample_factory("два слова", image_id="news-a", category="newspaper"),
        sample_factory("котъ", image_id="news-b", category="newspaper"),
        sample_factory("три", image_id="metric-a", category="metric_book"),
        sample_factory("ѣ", image_id="revision-a", category="revision_list"),
        sample_factory("черновик", image_id="draft-a", category="revision_list", status="draft"),
    ]
    store = LocalStorage(tmp_path)

    for engine in ("manuscript", "crnn"):
        for index, sample in enumerate(pages):
            failed = engine == "crnn" and sample.image_id == "metric-a"
            prediction = (
                "два словъ"
                if engine == "crnn" and sample.image_id == "news-a"
                else (sample.transcript.original_text)
            )
            result = result_for(
                sample,
                prediction,
                status="failed" if failed else "success",
                version="unavailable" if failed else "synthetic-v1",
                seconds=2 if failed else 1,
            ).model_copy(
                update={
                    "engine": f"gpu-node-{engine}",
                    "configuration": {"line_segmentation": {"fixture_page": index}}
                    if engine == "crnn"
                    else {},
                }
            )
            store.write(f"runs/{engine}/{sample.image_id}.json", result.model_dump(mode="json"))

    config = EvaluationConfig(include_synthetic=True, approved_pages_only=True, soft_enabled=False)
    runs = [tmp_path / "runs" / engine for engine in ("manuscript", "crnn")]
    report = evaluate_dataset(tmp_path, runs, config)
    report["gpu_trial_operations"] = gpu_trial.execution_summary(
        report, {p.image_id: p for p in pages[:-1]}, ("manuscript", "crnn")
    )
    output = tmp_path / "out"
    export_report(report, output)
    saved = json.loads((output / "report.json").read_text(encoding="utf-8"))

    assert saved["status"] == "EVALUATED" and not saved["input_errors"]
    assert {row["image_id"] for row in saved["units"]} == {p.image_id for p in pages[:-1]}
    assert len(saved["models"]) == 3  # Two model runs plus the unversioned failure group.
    pair = next(
        item for item in saved["paired_comparisons"] if item["document_type"] == "newspaper"
    )
    assert [item["image_id"] for item in pair["shared_units"]] == ["news-a", "news-b"]
    assert [item["reference_sha256"] for item in pair["shared_units"]] == [
        reference_digest(page) for page in pages[:2]
    ]
    assert sorted(score["metrics"]["diplomatic"]["cer"]["rate"] for score in pair["scores"]) == [
        0,
        1 / 13,
    ]
    assert sorted(score["metrics"]["diplomatic"]["wer"]["rate"] for score in pair["scores"]) == [
        0,
        1 / 3,
    ]
    failed = saved["gpu_trial_operations"]["crnn"]["metric_book"]
    assert failed["failed"] == 1 and failed["wall_seconds"] == 2
    assert failed["errors_by_code"] == {"SYNTHETIC_FAILURE": 1}
    assert (output / "aggregates.csv").is_file()
    with (output / "executions.csv").open(encoding="utf-8", newline="") as source:
        assert len(list(csv.DictReader(source))) == 8
    repeat = evaluate_dataset(tmp_path, runs, config)
    for key in ("config_sha256", "samples_sha256", "results_provenance", "paired_comparisons"):
        assert repeat[key] == report[key]


def test_gpu_trial_refuses_to_collect_without_real_approved_pages(
    sample_factory, tmp_path, monkeypatch, capsys
):
    sample_factory()

    def do_not_run(*args):
        pytest.fail("A synthetic approval cannot authorize a real Gateway trial")

    monkeypatch.setattr(gpu_trial, "run_trial", do_not_run)
    output = tmp_path / "trial"
    assert (
        gpu_trial.main(["--benchmark-root", str(tmp_path), "--run-gpu", "--output", str(output)])
        == 2
    )
    inventory = json.loads(capsys.readouterr().out)
    assert inventory["status"] == "NO_APPROVED_REAL_PAGES"
    assert inventory["approved_real_pages"] == {
        "newspaper": 0,
        "metric_book": 0,
        "revision_list": 0,
    }
    assert inventory["synthetic_pages_excluded"] == 1 and not output.exists()
