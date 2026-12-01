"""Real OCR DTO projection into extraction; no HTTP server or language model."""

from types import SimpleNamespace

import pytest
from genealogy_api.pipeline import extraction_input
from genealogy_extraction import ExtractionRequest
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.segmentation import record_units
from genealogy_ocr.api import OCRService
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Result
from test_remote_ocr import page as page


def test_ocr_uncertainty_survives_api_but_correction_drops_stale_structure(page, tmp_path):
    page = page.model_copy(update={"synthetic": True})
    text = "Запись №1. Рождение\nРодившийся: Иванъ"
    structure = {
        "status": "ambiguous",
        "assignment_status": "unavailable",
        "areas": [],
        "fragments": [],
        "records": [],
    }

    def execute(sample, root, config, weights):
        return Result(
            schema_version="1.0",
            engine=config.engine,
            model_id=config.model_id,
            model_version="synthetic-test",
            image_id=sample.image_id,
            image_sha256=sample.image.sha256,
            synthetic=sample.synthetic,
            recognized_text=text,
            regions=[],
            runtime={"seconds": 0, "includes_model_loading": False},
            device={"kind": "cpu", "name": "cpu"},
            configuration={"document_structure": structure},
            status="success",
            errors=[],
        )

    service = OCRService(
        tmp_path,
        tmp_path,
        {page.model: Profile(adapter={"engine": "rapidocr", "weights": "fixture"})},
        executor=execute,
    )
    outcome = service.recognize_page(page)
    assert outcome.status == "completed"
    artifact = {"stage": "recognition", "data": outcome.model_dump(mode="json")}
    legacy_text, legacy_fragments = extraction_input(artifact, 1)
    value, fragments, actual = extraction_input(artifact, 1, include_structure=True)
    assert (legacy_text, legacy_fragments) == (value, fragments)
    assert actual == structure
    request = ExtractionRequest(
        document_id="doc",
        page_id="page",
        source_id="source",
        input_version_id="ocr-v1",
        text=value,
        fragments=fragments,
        structure=actual,
        document_type="metric_book",
    )
    client = SimpleNamespace(
        settings=SimpleNamespace(model="synthetic-test"),
        complete=lambda *a: pytest.fail("ambiguous OCR must not invoke Qwen"),
    )
    result = QwenExtractor(client).extract(request)
    assert not result.facts and result.records[0].uncertain
    corrected = extraction_input(
        {"stage": "correction", "data": {"text": text, "document_structure": structure}},
        1,
        include_structure=True,
    )
    assert corrected == (text, [], None)
    request = request.model_copy(
        update={"input_version_id": "correction-v2", "fragments": [], "structure": None}
    )
    assert any(not unit.review_only for unit in record_units(request))
