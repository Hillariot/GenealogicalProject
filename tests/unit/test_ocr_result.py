import json
from pathlib import Path

import pytest
from genealogy_ocr.api import DocumentOutcome, DocumentRequest, OCRService, PageOutcome, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import RunError
from genealogy_ocr.result import OCRDocumentResult
from pydantic import ValidationError
from test_ocr_package import synthetic

ROOT = Path(__file__).resolve().parents[2]
ARCHIVED_RESULT = ROOT / "docs/ocr/b02/real/newspaper_01.json"


def test_projection_reads_archived_outcome_without_changing_legacy_json():
    raw = json.loads(ARCHIVED_RESULT.read_text(encoding="utf-8"))
    outcome = PageOutcome.model_validate(raw)
    document = DocumentOutcome(
        document_id=outcome.source.ids.document_id, status=outcome.status, pages=[outcome]
    )
    result = document.to_ocr_result(image_refs={outcome.source.ids.page_id: "originals/scan.jpg"})
    page = result.pages[0]
    assert OCRDocumentResult.model_validate_json(result.model_dump_json()) == result
    assert page.image_ref == "originals/scan.jpg"
    assert page.image_sha256 == outcome.source.image.sha256
    assert page.recognized_text == outcome.attempts[-1].result.recognized_text
    assert page.provider == "tesseract"
    assert page.provider_version and page.model_version
    assert page.fragments[0].bbox == (143, 28, 212, 74)
    assert page.fragments[0].confidence == pytest.approx(0.90964561)
    assert any(fragment.kind == "line" and fragment.bbox is None for fragment in page.fragments)
    assert outcome.model_dump(mode="json") == raw


def test_document_projection_normalizes_multiple_providers_and_partial_status(tmp_path):
    first = PageRequest.model_validate_json(
        (
            ROOT / "examples/genealogy-service/services/recognition/examples/page.request.json"
        ).read_text(encoding="utf-8")
    ).model_dump()
    first["model"] = "first"
    first["page_number"] = 2
    second = {
        **first,
        "processing_id": "another-page",
        "page_number": 7,
        "model": "second",
        "source_ids": {**first["source_ids"], "page_id": "second-page"},
    }

    def executor(sample, root, config, weights):
        result = synthetic(sample, root, config, weights)
        if config.engine == "tesseract":
            result.configuration["text_layout"] = [
                {"kind": "block", "bbox": [0, 0, 20, 10], "text": "Тестъ ѣ і"},
                {"kind": "line", "bbox": [0, 0, 15, 10], "text": "Тестъ ѣ і"},
            ]
        else:
            result.configuration.update(
                confidence_scale="PaddleOCR native rec_score 0..1",
                observations=[
                    {
                        "fragment_id": "fragment-000000",
                        "region_id": None,
                        "reading_order": 0,
                        "recognized_text": "Тестъ ѣ і",
                        "confidence": 0.0,
                    }
                ],
            )
            result.status = "partial"
            result.errors.append(RunError(code="partial-output", message="Missing a fragment"))
        return result

    service = OCRService(
        tmp_path,
        tmp_path,
        {
            "first": Profile(adapter={"engine": "tesseract", "weights": "local"}),
            "second": Profile(adapter={"engine": "paddleocr", "weights": "local"}),
        },
        executor=executor,
    )
    request = DocumentRequest(document_id=first["source_ids"]["document_id"], pages=[second, first])
    outcome = service.recognize_document(request)
    legacy_json = outcome.model_dump_json()
    result = DocumentOutcome.model_validate_json(legacy_json).to_ocr_result()
    assert outcome.pages[0].request.page_number == 7
    assert outcome.model_dump_json() == legacy_json
    assert result.status == "partial"
    assert [page.page_number for page in result.pages] == [2, 7]
    assert [page.provider for page in result.pages] == ["tesseract", "paddleocr"]
    assert [fragment.kind for fragment in result.pages[0].fragments] == ["block", "line"]
    assert result.pages[0].fragments[1].bbox == (0, 0, 15, 10)
    assert result.pages[1].fragments[0].confidence == 0.0
    assert result.pages[1].fragments[0].bbox is None
    assert result.pages[1].errors[0].code == "partial-output"


def test_projection_respects_model_version_rejection(tmp_path):
    request = PageOutcome.model_validate_json(ARCHIVED_RESULT.read_bytes()).request
    service = OCRService(
        tmp_path,
        tmp_path,
        {
            request.model: Profile(
                adapter={"engine": "tesseract", "weights": "local"},
                expected_model_version="sha256:" + "0" * 64,
            )
        },
        executor=synthetic,
    )
    outcome = service.recognize_page(request)
    page = outcome.to_ocr_page_result()
    assert outcome.attempts[-1].result.recognized_text == "Тестъ ѣ і"
    assert page.status == "failed"
    assert page.recognized_text is None and not page.fragments
    assert page.errors[0].code == "MODEL_VERSION_MISMATCH"


def test_optional_fields_and_provider_not_known_to_runtime():
    payload = {
        "document_id": "doc-1",
        "document_type": "newspaper",
        "status": "completed",
        "pages": [
            {
                "page_id": "page-1",
                "page_number": 1,
                "document_type": "newspaper",
                "image_id": "image-1",
                "image_sha256": "0" * 64,
                "recognized_text": "Текст",
                "provider": "future-provider",
                "status": "completed",
                "fragments": [{"kind": "line", "text": "Текст", "order": 0}],
            }
        ],
    }
    result = OCRDocumentResult.model_validate(payload)
    assert (
        OCRDocumentResult.model_validate_json(result.model_dump_json(exclude_none=True)) == result
    )
    page = result.pages[0]
    assert page.image_ref is page.model_id is page.model_version is page.provider_version is None
    assert page.fragments[0].bbox is page.fragments[0].confidence is None
    assert not page.errors
    payload["pages"].append({**payload["pages"][0], "page_number": 2})
    with pytest.raises(ValidationError, match="unique IDs"):
        OCRDocumentResult.model_validate(payload)
