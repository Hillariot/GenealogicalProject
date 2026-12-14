from hashlib import sha256

from genealogy_api.config import Settings
from genealogy_api.pipeline import compatible_continuation, continuation_marker
from genealogy_extraction.compatibility import processing_fingerprint
from genealogy_extraction.core import ExtractionRequest, ExtractionResult


def test_exact_predecessor_required_for_continuation_reuse():
    def previous(text):
        return ExtractionResult(
            request=ExtractionRequest(
                document_id="doc",
                source_id="archive",
                page_id="page-1",
                input_version_id="text-1",
                text=text,
            ),
            text_sha256=sha256(text.encode()).hexdigest(),
            mentions=[],
            facts=[],
            spans=[],
            limitations=[],
        )

    a = previous("Прежний текст")
    b = previous("Текст изменён")
    data = {"records": [{"continued": True}], "limitations": [continuation_marker(a)]}
    assert compatible_continuation(data, a)
    assert not compatible_continuation(data, b)
    assert not compatible_continuation(data, None)
    assert not compatible_continuation({"records": [{"continued": True}]}, a)
    assert compatible_continuation({"records": [{"continued": False}]}, b)


def test_model_alias_and_explicit_revision_both_invalidate_artifact_identity():
    baseline = Settings(postgres_password="synthetic")
    alias = baseline.model_copy(
        update={"qwen": baseline.qwen.model_copy(update={"model": "different"})}
    )
    changes = baseline.model_copy(
        update={"nlp_model_revision": "Qwen3.8-27B/IQ3_XXS/revision-test"}
    )
    assert len({processing_fingerprint(x) for x in (baseline, alias, changes)}) == 3
