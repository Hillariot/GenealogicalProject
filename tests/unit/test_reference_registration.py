"""Manual review protocol tests use synthetic-built pixels declared as test-only real drafts, never quality evidence."""

import hashlib
from datetime import UTC, datetime

import pytest
from genealogy_ocr.data import HumanReview, Sample, reference_digest
from genealogy_ocr.local import LocalStorage
from PIL import Image

from experiments.ocr_benchmark.register_reviewed import register


def test_exact_manual_review_required_without_inventing_approval(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    Image.new("RGB", (10, 10), "white").save(root / "test.png")
    sample = Sample(
        schema_version="1.0",
        image_id="test-review",
        document_type="newspaper",
        synthetic=False,
        page_number=1,
        image={
            "path": "test.png",
            "sha256": hashlib.sha256((root / "test.png").read_bytes()).hexdigest(),
            "width": 10,
            "height": 10,
        },
        source={"description": "Test-only manually supplied review fixture"},
        language="ru",
        script="printed",
        orthography="unknown",
        quality={"assessment": "unknown"},
        transcript={"status": "draft", "original_text": "Тестъ"},
    )
    store = LocalStorage(root)
    store.write("draft.json", sample.model_dump(mode="json"))
    # Fixture reviewer is explicit test input, not a claim of a real human review.
    review = HumanReview(
        reviewer_id="test-only-reviewer",
        checked_at=datetime.now(UTC),
        decision="approved",
        content_sha256="0" * 64,
    )
    store.write("review.json", review.model_dump(mode="json"))
    with pytest.raises(ValueError):
        register(root, "draft.json", root / "review.json", tmp_path / "refused")
    assert not (tmp_path / "refused").exists()
    review.content_sha256 = reference_digest(sample)
    store.write("review.json", review.model_dump(mode="json"))
    output = register(root, "draft.json", root / "review.json", tmp_path / "accepted")
    saved = Sample.model_validate_json((output / "samples/newspaper/test-review.json").read_bytes())
    assert saved.transcript.review == review
    assert (
        Sample.model_validate_json((root / "draft.json").read_bytes()).transcript.status == "draft"
    )
    with pytest.raises(FileExistsError):
        register(root, "draft.json", root / "review.json", output)
