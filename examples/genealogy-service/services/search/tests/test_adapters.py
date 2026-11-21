import copy
import hashlib
import json
from pathlib import Path

import pytest
from genealogy_matching.relationships import build_context, extract_direct_evidence
from genealogy_search import (
    AuthorizedSource,
    EvidenceAssembler,
    SearchCandidate,
    SearchPage,
    SnapshotSource,
    from_extraction_artifact,
    from_structured_result,
    from_text_artifact,
    with_confirmed_links,
)


def test_extraction_adapter_preserves_archive_envelope_sha_and_approximate_facts(
    extraction_artifact,
):
    page = from_extraction_artifact(extraction_artifact, current=True)
    assert page.dataset.artifact_sha256 == "a" * 64
    assert page.archive_description == {"fond": "synthetic-1"}
    facts = page.dataset.record(page.dataset.mentions[0].id).birth_dates
    assert facts[0].precision == "approximate" and facts[0].value == "1860"
    assert len(facts) == 2


def test_text_result_without_extraction_has_no_invented_identity(correction_artifact, analysis):
    before = copy.deepcopy(correction_artifact)
    page = from_text_artifact(correction_artifact, current=True)
    candidate = SearchCandidate(input_version_id="correction-2", quote=page.text_version.text)
    hit = EvidenceAssembler().assemble(candidate, page, analysis)
    assert hit.kind == "ocr_text" and hit.mention_id is None
    assert hit.original_name is None and hit.extraction_version_id is None
    assert hit.region is None and hit.review_matches_url is None
    assert hit.text_artifact_sha256 == "b" * 64
    assert hit.text_sha256 == hashlib.sha256(hit.quote.encode()).hexdigest()
    assert hit.analysis.ambiguities and correction_artifact == before


@pytest.mark.parametrize(
    "change",
    [
        lambda a: a.update(id="other"),
        lambda a: a.update(page_id="other"),
        lambda a: a.update(document_id="other"),
        lambda a: a.update(parent_version_id="other"),
        lambda a: a.update(sha256="not-a-digest"),
        lambda a: a["payload"]["source_snapshot"].update(original_text="different"),
        lambda a: a["payload"]["source_snapshot"].update(id="bad/id"),
    ],
)
def test_text_adapter_rejects_inconsistent_ids_digests_and_text(correction_artifact, change):
    change(correction_artifact)
    with pytest.raises(ValueError):
        from_text_artifact(correction_artifact, current=True)


def test_structured_join_preserves_versions_and_invalidates_reviewed_page(
    extraction_artifact, structured
):
    before = copy.deepcopy(structured)
    artifacts = {"extraction-1": extraction_artifact}
    page = from_structured_result(structured, artifacts=artifacts, current=True)[0]
    assert page.current and page.dataset.extraction_version_id == "extraction-1"
    assert structured == before
    structured["pages"][0]["review"] = {
        "revision": "c" * 64,
        "base_sha256": "a" * 64,
        "applied_correction_ids": ["structured-1"],
        "field_corrections": {"mention:m": "structured-1"},
        "needs_recalculation": True,
    }
    reviewed = from_structured_result(structured, artifacts=artifacts, current=True)[0]
    assert not reviewed.current and reviewed.review.correction_ids == ("structured-1",)
    assert reviewed.dataset == page.dataset
    structured["pages"][0]["review"]["base_sha256"] = "d" * 64
    with pytest.raises(ValueError, match="checksum"):
        from_structured_result(structured, artifacts=artifacts, current=True)


def test_structured_stale_and_missing_extraction_are_explicit(extraction_artifact, structured):
    artifacts = {"extraction-1": extraction_artifact}
    structured["pages"][0]["status"] = "stale"
    with pytest.raises(ValueError, match="Stale"):
        from_structured_result(structured, artifacts=artifacts, current=True)
    assert not from_structured_result(
        structured, artifacts=artifacts, current=True, allow_stale=True
    )[0].current
    structured["pages"] = [{"page_id": "page-1", "status": "not_extracted"}]
    assert from_structured_result(structured, artifacts={}, current=True) == ()


def test_snapshot_defensive_copies_and_fail_closed_access(page):
    source = SnapshotSource((page,))
    loaded = source.get(page.text_version.id)
    assert loaded == page and loaded is not page
    allow = [True]
    guarded = AuthorizedSource(
        source, lambda document, origin: allow[0] and document == "doc-1" and origin == "source-1"
    )
    assert guarded.get(page.text_version.id) == page
    allow[0] = False
    with pytest.raises(PermissionError):
        guarded.get(page.text_version.id)
    with pytest.raises(KeyError):
        source.get("missing")
    with pytest.raises(ValueError):
        source.get("../bad")
    with pytest.raises(ValueError):
        SnapshotSource((page, page))


def test_recorded_recognition_dto_is_read_without_running_an_ocr_engine():
    from genealogy_ocr.api import PageOutcome

    path = Path(__file__).resolve().parents[5] / "docs/ocr/b02/real/newspaper_01.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    outcome = PageOutcome.model_validate(raw)
    version = "recorded-recognition"
    ids = outcome.source.ids
    source = {"id": ids.source_id, "original_text": outcome.attempts[-1].result.recognized_text}
    artifact = {
        "id": version,
        "document_id": ids.document_id,
        "page_id": ids.page_id,
        "parent_version_id": None,
        "kind": "recognition",
        "sha256": "f" * 64,
        "payload": {
            "schema_version": "1.0",
            "stage": "recognition",
            "artifact_version_id": version,
            "document_id": ids.document_id,
            "page_id": ids.page_id,
            "input_version_id": None,
            "source_snapshot": source,
            "data": raw,
        },
    }
    page = from_text_artifact(artifact, current=True)
    assert page.text_kind == "recognition" and page.text_version.text == source["original_text"]
    assert page.regions
    for region in page.regions:
        assert page.text_version.text[region.start : region.end] == region.quote
        assert region.bbox[2] <= outcome.source.image.width
    artifact["payload"]["source_snapshot"]["id"] = "wrong-source"
    with pytest.raises(ValueError, match="source"):
        from_text_artifact(artifact, current=True)


def test_unreviewed_c02_proposals_cannot_be_treated_as_confirmed_links(page):
    from genealogy_extraction import BaselineExtractor, ExtractionRequest
    from genealogy_matching import from_extraction
    from genealogy_search import from_dataset

    result = BaselineExtractor().extract(
        ExtractionRequest(
            document_id="doc",
            page_id="page",
            source_id="source",
            input_version_id="text",
            text="Иванов Иван Иванович — сын Петров Петр Петрович.",
        )
    )
    dataset = from_extraction(result)
    ctx = build_context(dataset)
    proposals = extract_direct_evidence(ctx).proposals
    assert proposals
    other = from_dataset(dataset, current=True)
    with pytest.raises(ValueError):
        with_confirmed_links(other, proposals)


def test_confirmed_c02_link_requires_matching_endpoints_text_and_citations():
    from datetime import UTC, datetime

    from genealogy_extraction import BaselineExtractor, ExtractionRequest
    from genealogy_matching import ResearcherConfirmation, from_extraction
    from genealogy_matching.relationships.inference_models import ConfirmedKinship
    from genealogy_search import from_dataset

    result = BaselineExtractor().extract(
        ExtractionRequest(
            document_id="doc",
            page_id="page",
            source_id="source",
            input_version_id="text",
            text="Иванов Иван Иванович — сын Петров Петр Петрович.",
        )
    )
    dataset = from_extraction(result)
    proposal = extract_direct_evidence(build_context(dataset)).proposals[0]
    link = ConfirmedKinship(
        id="reviewed-1",
        subject_id=proposal.subject.key,
        object_id=proposal.object.key,
        relationship=proposal.relationship,
        source_refs=proposal.source_refs,
        confirmation=ResearcherConfirmation(
            researcher_id="researcher",
            confirmed_at=datetime.now(UTC),
            basis="Synthetic external review",
        ),
    )
    page = from_dataset(dataset, current=True)
    joined = with_confirmed_links(page, (link,))
    assert joined.confirmed_links == (link,) and not page.confirmed_links
    bad = link.model_dump() | {"object_id": "missing"}
    with pytest.raises(ValueError):
        SearchPage.model_validate(joined.model_dump() | {"confirmed_links": [bad]})
