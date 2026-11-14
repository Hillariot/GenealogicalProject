"""Offline tests for the metrical-book provider and OCR-01 projection."""

import pytest
from genealogy_ocr import adapters, metric
from genealogy_ocr.api import OCRService
from genealogy_ocr.contracts import Profile
from genealogy_ocr.result import OCRPageResult
from PIL import Image
from test_ocr_package import page as page


def test_partial_metric_result_preserves_text_boxes_and_review_ids(page, tmp_path, monkeypatch):
    page.document_type = "metric_book"
    for name in metric.WEIGHT_FILES:
        path = tmp_path / "metric" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"unit-test fixture")

    polygons = [
        [[0, 0], [3, 0], [3, 2], [0, 2]],
        [[3, 2], [7, 2], [7, 4], [3, 4]],
        [[7, 4], [11, 4], [11, 6], [7, 6]],
    ]

    class Reader:
        outputs = iter([("крещенъ", 0.95), ("Вѣнчаніе Ѳеодора", 0.4), None])

        def transcribe(self, image):
            assert image.width > 0 and image.height > 0
            result = next(self.outputs)
            if result is None:
                raise RuntimeError("Bad line")
            return result

    def backend(config, image, weights, work):
        with Image.open(image) as raster:
            fragments, errors = metric.transcribe_regions(raster, polygons, Reader())
        return {
            "text": "\n".join(item["text"] for item in fragments),
            "fragments": fragments,
            "errors": errors,
            "device": "cpu",
            "confidence_scale": metric.CONFIDENCE_SCALE,
        }

    monkeypatch.setattr(adapters, "python_backend", backend)
    service = OCRService(
        tmp_path,
        tmp_path,
        {page.model: Profile(adapter={"engine": "metric-htr", "weights": "metric"})},
    )
    outcome = service.recognize_page(page)
    output = outcome.to_ocr_page_result(image_ref="/document/page/image")
    assert OCRPageResult.model_validate_json(output.model_dump_json()) == output
    assert output.status == "partial" and output.quality_note
    assert output.recognized_text == "крещенъ\nВѣнчаніе Ѳеодора\n"
    assert [(f.kind, f.bbox, f.confidence) for f in output.fragments] == [
        ("line", (0, 0, 3, 2), 0.95),
        ("line", (3, 2, 7, 4), 0.4),
        ("line", (7, 4, 11, 6), None),
    ]
    assert [(error.code, error.region_id) for error in output.errors] == [
        ("metric_line_review", output.fragments[1].fragment_id),
        ("metric_line_unrecognized", output.fragments[2].fragment_id),
    ]
    assert [f.review_status for f in output.fragments] == [None, "review_required", "unrecognized"]
    assert "review_status" not in output.fragments[0].model_dump(mode="json")
    assert output.fragments[2].text == ""


def test_metric_loader_rejects_unpinned_checkpoint(tmp_path):
    (tmp_path / metric.CHECKPOINT).write_bytes(b"not the supported checkpoint")
    with pytest.raises(ValueError, match="checkpoint differs"):
        metric.load_recognizer(tmp_path)


def test_historical_htr_rejects_newspaper(page, tmp_path):
    profile = Profile(adapter={"engine": "metric-htr", "weights": "metric"})
    outcome = OCRService(tmp_path, tmp_path, {page.model: profile}).recognize_page(page)
    assert outcome.status == "failed"
    assert (
        "requires a metrical book or revision list" in outcome.attempts[0].result.errors[0].message
    )
