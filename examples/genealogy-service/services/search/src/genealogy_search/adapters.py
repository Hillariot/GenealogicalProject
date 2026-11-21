"""Offline snapshots of existing public DTOs. No HTTP, SQL or source writes."""

import hashlib
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from genealogy_matching.adapters import from_artifact, from_structured
from genealogy_matching.models import Digest, Identifier, MatchingDataset, TextVersion
from genealogy_matching.relationships.inference_models import ConfirmedKinship
from pydantic import TypeAdapter

from .contracts import SourceReader
from .models import DocumentKind, ReviewSnapshot, SearchPage, VerifiedRegion


def from_dataset(
    dataset: MatchingDataset, *, current: bool, document_type: DocumentKind | None = None
) -> SearchPage:
    data = MatchingDataset.model_validate(dataset.model_dump())
    if len(data.inputs) != 1:
        raise ValueError("Supply one page and exact text version per snapshot")
    source = data.source_snapshot or {}
    return SearchPage(
        text_version=data.inputs[0],
        dataset=data,
        current=current,
        document_type=document_type,
        archive_description=source.get("archive_description"),
        source_url=source.get("url"),
    )


def from_extraction_artifact(
    artifact: Mapping[str, Any], *, current: bool, document_type: DocumentKind | None = None
) -> SearchPage:
    """C-01 performs the immutable extraction/source/text join and ID validation."""
    return from_dataset(from_artifact(artifact), current=current, document_type=document_type)


def from_text_artifact(
    artifact: Mapping[str, Any], *, current: bool, document_type: DocumentKind | None = None
) -> SearchPage:
    """Consume API-verified ArtifactRead, not untrusted files or arbitrary blob JSON.

    Stored envelope SHA is supplied by the trusted API. It cannot be recomputed
    from its public projection. Text digest is computed independently here.
    """
    payload = artifact["payload"]
    kind = artifact["kind"]
    if kind not in {"recognition", "correction"} or (
        payload["schema_version"] != "1.0" or payload["stage"] != kind
    ):
        raise ValueError("Expected a version 1.0 recognition or correction artifact")
    for outer, inner in (
        ("id", "artifact_version_id"),
        ("document_id", "document_id"),
        ("page_id", "page_id"),
        ("parent_version_id", "input_version_id"),
    ):
        if artifact[outer] != payload[inner]:
            raise ValueError("Artifact identifiers differ from payload")
    for key in ("id", "document_id", "page_id"):
        TypeAdapter(Identifier).validate_python(artifact[key])
    TypeAdapter(Digest).validate_python(artifact["sha256"])
    source = payload["source_snapshot"]
    regions = []
    if kind == "recognition":
        # Optional B dependency is imported only when this adapter is called.
        from genealogy_ocr.api import PageOutcome

        outcome = PageOutcome.model_validate(payload["data"])
        ids = outcome.source.ids
        if artifact["parent_version_id"] is not None or (
            ids.document_id,
            ids.page_id,
            ids.source_id,
        ) != (artifact["document_id"], artifact["page_id"], source["id"]):
            raise ValueError("Recognition source differs from artifact")
        projected = outcome.to_ocr_page_result()
        if projected.status == "failed" or projected.recognized_text is None:
            raise ValueError("Failed OCR has no searchable text")
        text = projected.recognized_text
        if document_type is not None and document_type != projected.document_type:
            raise ValueError("Document type differs from OCR")
        document_type = projected.document_type
    else:
        TypeAdapter(Identifier).validate_python(artifact["parent_version_id"])
        text = payload["data"]["text"]
    if source["original_text"] != text:
        raise ValueError("Source snapshot differs from exact input text")
    version = TextVersion(
        id=artifact["id"],
        source_id=source["id"],
        document_id=artifact["document_id"],
        page_id=artifact["page_id"],
        text=text,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    if kind == "recognition":
        for fragment in projected.fragments:
            # Native geometry alone does not locate repeated or rewritten text.
            if (
                fragment.fragment_id
                and fragment.bbox
                and fragment.text
                and text.count(fragment.text) == 1
            ):
                start = text.index(fragment.text)
                regions.append(
                    VerifiedRegion(
                        fragment_id=fragment.fragment_id,
                        input_version_id=version.id,
                        text_sha256=version.sha256,
                        start=start,
                        end=start + len(fragment.text),
                        quote=fragment.text,
                        bbox=fragment.bbox,
                        image_width=outcome.source.image.width,
                        image_height=outcome.source.image.height,
                    )
                )
    return SearchPage(
        text_version=version,
        current=current,
        document_type=document_type,
        text_kind=kind,
        text_artifact_sha256=artifact["sha256"],
        regions=tuple(regions),
        archive_description=source.get("archive_description"),
        source_url=source.get("url"),
    )


def from_structured_result(
    response: Mapping[str, Any],
    *,
    artifacts: Mapping[str, Mapping[str, Any]],
    current: bool,
    allow_stale: bool = False,
    document_type: DocumentKind | None = None,
) -> tuple[SearchPage, ...]:
    """Keep immutable B evidence and review revision distinct.

    Effective field edits are not silently substituted into original OCR evidence.
    Like C-01, pages requiring recalculation are noncurrent. Use text-artifact
    snapshots independently for pages without extraction.
    """
    datasets = from_structured(response, artifacts=artifacts, allow_stale=allow_stale)
    pages = {p["page_id"]: p for p in response["pages"]}
    result = []
    for data in datasets:
        raw = pages[data.inputs[0].page_id]
        review = raw.get("review")
        saved_review = None
        if review is not None:
            saved_review = ReviewSnapshot(
                revision=review["revision"],
                base_sha256=review["base_sha256"],
                correction_ids=tuple(review["applied_correction_ids"]),
                needs_recalculation=review["needs_recalculation"],
            )
            if not set(review["field_corrections"].values()) <= set(saved_review.correction_ids):
                raise ValueError("Field correction is absent from applied correction IDs")
        usable = (
            current
            and data.input_status == "available"
            and not (
                saved_review and (saved_review.correction_ids or saved_review.needs_recalculation)
            )
        )
        page = from_dataset(data, current=usable, document_type=document_type)
        result.append(SearchPage.model_validate({**page.model_dump(), "review": saved_review}))
    return tuple(result)


class SnapshotSource:
    """Read-only defensive copies of already authorized, explicitly versioned pages."""

    def __init__(self, pages: Iterable[SearchPage]):
        self._pages: dict[str, SearchPage] = {}
        for page in pages:
            snapshot = SearchPage.model_validate(page.model_dump())
            key = snapshot.text_version.id
            if key in self._pages:
                raise ValueError("Duplicate input version ID")
            self._pages[key] = snapshot

    def get(self, input_version_id: str) -> SearchPage:
        TypeAdapter(Identifier).validate_python(input_version_id)
        return SearchPage.model_validate(self._pages[input_version_id].model_dump())


class AuthorizedSource:
    """Recheck source visibility on every read using the caller's authenticated policy.

    A principal name or local ID is never interpreted as proof of authorization.
    Denied reads fail closed; the engine returns no partial result or counts.
    """

    def __init__(self, source: SourceReader, may_read: Callable[[str, str], bool]):
        self._source, self._may_read = source, may_read

    def get(self, input_version_id: str) -> SearchPage:
        page = SearchPage.model_validate(self._source.get(input_version_id).model_dump())
        if not self._may_read(page.text_version.document_id, page.text_version.source_id):
            raise PermissionError("Search source is not accessible")
        return page


def with_confirmed_links(page: SearchPage, links: Iterable[ConfirmedKinship]) -> SearchPage:
    """Attach externally reviewed C-02 assertions after the caller checks freshness.

    C-02 validates endpoints, text digests, citations and exact source metadata.
    Automatic RelationshipProposal objects cannot satisfy ConfirmedKinship.
    """
    return SearchPage.model_validate({**page.model_dump(), "confirmed_links": tuple(links)})
