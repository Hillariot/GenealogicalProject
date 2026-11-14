"""Revision-list integration through the existing OCR document boundary."""

from pathlib import Path

from genealogy_ocr import adapters, metric
from genealogy_ocr.api import DocumentRequest, OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import digest_file, digest_json
from genealogy_ocr.result import OCRDocumentResult
from test_ocr_package import page as page


def test_revision_list_keeps_sheet_order_and_unassigned_text(page, tmp_path, monkeypatch):
    root = tmp_path / "metric"
    root.mkdir()
    for filename in metric.WEIGHT_FILES:
        (root / filename).write_bytes(b"unit-test fixture")
    inventory = {filename: digest_file(root / filename) for filename in metric.WEIGHT_FILES}
    profile = Profile(
        adapter={"engine": "metric-htr", "weights": "metric"},
        expected_model_version="sha256:" + digest_json(inventory),
    )

    def backend(config, image, weights, work):
        fragments = [
            {"text": "Иванъ", "bbox": [0, 0, 5, 3], "confidence": 0.92},
            {"text": "24", "bbox": [7, 0, 10, 3], "confidence": 0.96},
            {"text": "", "bbox": [0, 5, 5, 7], "confidence": 0.0},
        ]
        return {
            "text": "\n".join(f["text"] for f in fragments),
            "fragments": fragments,
            "errors": [
                {
                    "code": "metric_line_unrecognized",
                    "message": "Damaged ink",
                    "region_id": "fragment-000002",
                }
            ],
            "device": "cpu",
            "confidence_scale": metric.CONFIDENCE_SCALE,
        }

    monkeypatch.setattr(adapters, "python_backend", backend)
    data = page.model_dump()
    data["document_type"] = "revision_list"
    first = PageRequest.model_validate(data)
    data.update(
        page_number=2,
        processing_id="processing-2",
        image_id="image-2",
        source_ids={**data["source_ids"], "page_id": "page:2"},
    )
    second = PageRequest.model_validate(data)
    service = OCRService(tmp_path, tmp_path, {page.model: profile})
    outcome = service.recognize_document(
        DocumentRequest(document_id=first.source_ids.document_id, pages=[second, first])
    )
    output = outcome.to_ocr_result(image_refs={"page:1": "/scan/1", "page:2": "/scan/2"})
    assert OCRDocumentResult.model_validate_json(output.model_dump_json()) == output
    assert output.status == "partial"
    assert [(item.page_id, item.page_number) for item in output.pages] == [
        ("page:1", 1),
        ("page:2", 2),
    ]
    for item in output.pages:
        assert item.image_sha256 == page.image.sha256
        assert item.image_ref == f"/scan/{item.page_number}"
        assert "continuations" in item.quality_note
        assert item.recognized_text == "Иванъ\n24\n"
        assert [fragment.text for fragment in item.fragments] == ["Иванъ", "24", ""]
        assert all(
            fragment.kind == "line" and fragment.parent_id is None for fragment in item.fragments
        )
        assert item.fragments[2].bbox == (0, 5, 5, 7)
        assert item.fragments[2].review_status == "unrecognized"
    assert digest_file(Path(tmp_path) / "scan.png") == page.image.sha256
