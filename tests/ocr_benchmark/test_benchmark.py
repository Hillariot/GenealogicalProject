"""Semantic checks for isolated fixtures, never model accuracy tests."""

import json
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from devbridge.storage import LocalStorage

from .benchmark import (
    Result,
    Sample,
    approved_units,
    digest_file,
    load_sample,
    reference_digest,
    validate_dataset,
    validate_result,
)

ROOT = Path(__file__).parent
SAMPLE = ROOT / "samples/newspaper/synthetic-newspaper-001.json"
RESULT = ROOT / "runs/synthetic-fixtures/newspaper-success.json"


def sample_data():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def result_data():
    return json.loads(RESULT.read_text(encoding="utf-8"))


def test_fixtures_validate_and_synthetic_is_separate():
    summary = validate_dataset(ROOT)
    assert summary["samples"] == summary["results"] == 3
    assert summary["eligible_real"] == {}
    assert summary["eligible_synthetic"] == {"synthetic-newspaper-001": ["page", "line-001"]}
    for kind, model in [("sample", Sample), ("result", Result)]:
        schema = json.loads((ROOT / f"schemas/{kind}.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        generated = deepcopy(schema)
        generated.pop("$schema")
        assert generated == model.model_json_schema()
        paths = (ROOT / ("samples" if kind == "sample" else "runs")).glob("*/*.json")
        for path in paths:
            Draft202012Validator(schema).validate(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("status", ["missing_reference", "draft", "reviewed"])
def test_only_approved_units_are_eligible(status):
    data = sample_data()
    data["transcript"]["status"] = status
    data["regions"] = []
    if status != "reviewed":
        data["transcript"]["review"] = None
    else:
        data["transcript"]["review"]["decision"] = "reviewed"
    if status == "missing_reference":
        data["transcript"]["original_text"] = None
    assert approved_units(Sample.model_validate(data)) == []


def test_page_approval_does_not_approve_regions_or_rewrite_text():
    data = sample_data()
    region = data["regions"][0]["transcript"]
    region.update(status="draft", review=None)
    sample = Sample.model_validate(data)
    assert approved_units(sample) == ["page"]
    assert sample.transcript.original_text.endswith("Тестъ ѣ і ѳ ѵ")
    assert sample.transcript.normalized_text is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["transcript"].update(original_text="modernized"),
        lambda d: d["image"].update(sha256="0" * 64),
        lambda d: d["source"].update(archive="changed"),
        lambda d: d["regions"][0].update(bbox=[15, 100, 320, 140]),
        lambda d: d["transcript"]["review"].update(checked_at="2026-11-03T12:00:00"),
        lambda d: d["transcript"].update(review=None),
        lambda d: d["transcript"].update(normalized_text="Тест"),
        lambda d: d.update(unexpected="field"),
    ],
)
def test_stale_or_inconsistent_reference_is_rejected(mutate):
    data = sample_data()
    mutate(data)
    with pytest.raises(ValidationError):
        Sample.model_validate(data)


@pytest.mark.parametrize("bbox", [[0, 0, 0, 1], [-1, 0, 20, 30], [0, 0, 641, 10], [0.1, 0, 10, 10]])
def test_invalid_geometry_is_rejected(bbox):
    data = sample_data()
    data["regions"][0]["bbox"] = bbox
    with pytest.raises(ValueError):
        Sample.model_validate(data)


@pytest.mark.parametrize("field", ["region_id", "reading_order"])
def test_region_ids_and_reading_order_are_unique(field):
    data = sample_data()
    duplicate = deepcopy(data["regions"][0])
    duplicate["region_id"] = "different"
    duplicate["reading_order"] = 5
    duplicate[field] = data["regions"][0][field]
    data["regions"].append(duplicate)
    with pytest.raises(ValueError):
        Sample.model_validate(data)


@pytest.mark.parametrize("path", ["../outside.png", "C:/outside.png", "/outside.png"])
def test_image_paths_cannot_escape_root(path):
    data = sample_data()
    data["image"]["path"] = path
    with pytest.raises(ValueError):
        Sample.model_validate(data)


def test_image_bytes_must_match_checksum(tmp_path):
    root = tmp_path / "benchmark"
    shutil.copytree(ROOT, root)
    LocalStorage(root).write_text("images/synthetic/example.svg", "changed image")
    with pytest.raises(ValueError, match="checksum"):
        load_sample(root / "samples/newspaper/synthetic-newspaper-001.json", root)


def test_review_digest_is_bound_to_original_bytes():
    sample = load_sample(SAMPLE, ROOT)
    assert sample.image.sha256 == digest_file(ROOT / sample.image.path)
    assert reference_digest(sample) == sample.transcript.review.content_sha256


@pytest.mark.parametrize(
    "change",
    [
        {"status": "failed"},
        {"status": "partial"},
        {"recognized_text": None},
        {"runtime": {"seconds": -1, "includes_model_loading": False}},
    ],
)
def test_invalid_result_status_or_runtime_is_rejected(change):
    data = result_data()
    data.update(change)
    with pytest.raises(ValueError):
        Result.model_validate(data)


@pytest.mark.parametrize(
    "change",
    [
        {"image_id": "unknown-image"},
        {"image_sha256": "0" * 64},
        {"synthetic": False},
        {
            "regions": [
                {
                    "region_id": "bad",
                    "bbox": [0, 0, 999, 999],
                    "reading_order": 0,
                    "recognized_text": "text",
                }
            ]
        },
    ],
)
def test_result_must_match_sample_and_coordinate_space(change):
    data = result_data()
    data.update(change)
    with pytest.raises(ValueError):
        validate_result(Result.model_validate(data), load_sample(SAMPLE, ROOT))


def test_result_with_unknown_image_is_rejected_in_dataset(tmp_path):
    root = tmp_path / "benchmark"
    shutil.copytree(ROOT, root)
    data = result_data()
    data["image_id"] = "unknown-image"
    LocalStorage(root).write("runs/synthetic-fixtures/unknown.json", data)
    with pytest.raises(ValueError, match="unknown result"):
        validate_dataset(root)


def test_cli_read_only_validation():
    run = subprocess.run(
        [sys.executable, str(ROOT / "benchmark.py"), "validate"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["eligible_real"] == {}


def test_reserved_region_id_cannot_collide_with_page_unit():
    data = sample_data()
    data["regions"][0]["region_id"] = "page"
    with pytest.raises(ValueError, match="reserved"):
        Sample.model_validate(data)
