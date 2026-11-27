"""Read adapters. Call only with authenticated complete Backend responses.

No network/SQL and no imports of FastAPI/SQLAlchemy. C-03 imports are lazy.
"""

from ..models import MatchingDataset
from ..relationships.models import ProvenanceRef, RelationshipProposal
from .builder import dataset_fingerprint
from .models import GraphInput, GraphRelation, IdentityDecision


def from_match_detail(detail, datasets):
    """C-01 MatchingService.detail; incomplete history fails closed.

    Caller must retrieve all decisions (history_total == len(decisions), offset=0).
    A latest automatic revision never inherits an earlier revision's confirmation.
    """
    if detail["history_offset"] != 0 or detail["history_total"] != len(detail["decisions"]):
        raise ValueError("Complete identity decision history required")
    if detail["status"] == "proposed" or not detail["decisions"]:
        return None
    decision = detail["decisions"][-1]
    status = {"confirm": "confirmed", "reject": "rejected"}[decision["action"]]
    if status != detail["status"]:
        raise ValueError("Identity decision differs from effective status")
    mids = (detail["left"]["mention_id"], detail["right"]["mention_id"])
    owners = {m.id: d for d in datasets for m in d.mentions}
    if not set(mids) <= owners.keys():
        raise ValueError("Identity source mentions missing")
    fingerprints = tuple(sorted({dataset_fingerprint(owners[m]) for m in mids}))
    current = detail["current"] and decision["revision_id"] == detail["revision_id"]
    for key, mid in zip(("left", "right"), mids, strict=True):
        card = detail[key]
        data = owners[mid]
        current = (
            current
            and card["current"]
            and card["extraction_version_id"] == data.extraction_version_id
        )
        current = current and card["text_version_id"] in {v.id for v in data.inputs}
        current = (
            current
            and card["document_id"] in {v.document_id for v in data.inputs}
            and card["page_id"] in {v.page_id for v in data.inputs}
        )
    return IdentityDecision(
        proposal_id=detail["id"],
        revision_id=detail["revision_id"],
        decision_id=decision["id"],
        left=mids[0],
        right=mids[1],
        status=status,
        current=bool(current),
        input_fingerprints=fingerprints,
        source_record=detail,
    )


def from_proposal(proposal: RelationshipProposal, *, revision_id):
    proposal = RelationshipProposal.model_validate(proposal.model_dump())
    if proposal.status != "proposed":
        raise ValueError("Reviewed relations require the authenticated Backend adapter")
    return GraphRelation(
        relation_id=proposal.id,
        revision_id=revision_id,
        subject_id=proposal.subject.key,
        object_id=proposal.object.key,
        relationship=proposal.relationship,
        status=proposal.status,
        confidence_percent=proposal.confidence_percent,
        origin=proposal.origin,
        current=proposal.current,
        source_refs=proposal.source_refs,
        evidence=({"c02_proposal": proposal.model_dump(mode="json")},),
    )


def from_relation_read(value):
    """Actual C-02 RelationRead. Retain the reviewed revision's semantics and sources."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    reviewed = value["status"] in {"confirmed", "rejected"}
    if reviewed and (not value["reviewed_revision_id"] or not value["reviewed_relationship"]):
        raise ValueError("Reviewed relation requires its exact reviewed revision")
    refs = value["reviewed_source_refs"] if reviewed else value["source_refs"]
    # Backend hydrate adds navigation links to the strict C-02 provenance shape.
    # Keep the complete DTO in evidence; remove only these known presentation keys.
    navigation_keys = {"image_url", "text_url", "extraction_url"}
    refs = [{k: v for k, v in ref.items() if k not in navigation_keys} for ref in refs]
    spec = value["reviewed_relationship"] if reviewed else value["relationship"]
    current = value["reviewed_evidence_current"] if reviewed else value["evidence_current"]
    return GraphRelation(
        relation_id=value["id"],
        revision_id=value["revision_id"],
        reviewed_revision_id=value["reviewed_revision_id"],
        subject_id=value["source_endpoint"],
        object_id=value["target_endpoint"],
        relationship=spec,
        status=value["status"],
        confidence_percent=None
        if reviewed and value["reviewed_revision_id"] != value["revision_id"]
        else value["confidence_percent"],
        origin=value["origin"],
        current=bool(current),
        source_refs=tuple(ProvenanceRef.model_validate(r) for r in refs),
        evidence=({"backend_relation_read": value},),
    )


def from_search_result(result, sources, *, identities=(), relations=(), source_revision):
    """C-03 results select source pages, never establish an identity or kinship.

    SourceReader must read authoritative exact versions and recompute current in a
    consistent snapshot, not serve the index. No implicit latest-version fallback.
    Rebuild after document/index changes using a new source_revision token.
    """
    from genealogy_search.engine import validate_candidate
    from genealogy_search.models import SearchCandidate, SearchPage, SearchResult

    result = SearchResult.model_validate(result.model_dump())
    datasets = {}
    evidence = []
    warnings = []
    if result.truncated or result.offset or result.matched_in_pool > len(result.items):
        warnings.append("SEARCH_PARTIAL: graph covers selected search pages only")
    for hit in result.items:
        page = SearchPage.model_validate(sources.get(hit.input_version_id).model_dump())
        v = page.text_version
        if (
            hit.input_version_id,
            hit.source_id,
            hit.document_id,
            hit.page_id,
            hit.text_sha256,
            hit.text_artifact_sha256,
        ) != (v.id, v.source_id, v.document_id, v.page_id, v.sha256, page.text_artifact_sha256):
            raise ValueError("Search index differs from authoritative source")
        data = page.dataset
        if (hit.extraction_version_id, hit.extraction_artifact_sha256) != (
            data.extraction_version_id if data else None,
            data.artifact_sha256 if data else None,
        ):
            raise ValueError("Search extraction differs from authoritative source")
        validate_candidate(
            SearchCandidate(
                input_version_id=hit.input_version_id,
                mention_id=hit.mention_id,
                quote=hit.quote,
                start=hit.start,
                end=hit.end,
            ),
            page,
        )
        current = page.current and hit.current and hit.review == page.review
        if not current:
            warnings.append("SEARCH_STALE:" + hit.input_version_id)
        evidence.append(
            {
                "search_hit": hit.model_dump(mode="json"),
                "source_page": page.model_dump(mode="json"),
                "current": current,
            }
        )
        # OCR-only remains source evidence, even when the page has unrelated mentions.
        if hit.mention_id and data:
            data = MatchingDataset.model_validate(
                {**data.model_dump(), "input_status": "available" if current else "stale"}
            )
            key = v.id
            if key in datasets and datasets[key] != data:
                raise ValueError("Inconsistent source freshness in one snapshot")
            datasets[key] = data
    return GraphInput(
        datasets=tuple(datasets[k] for k in sorted(datasets)),
        identities=identities,
        relations=relations,
        evidence=tuple(evidence),
        diagnostics=tuple(warnings),
        source_revision=source_revision,
    )


def from_confirmed_kinship(link, dataset):
    """Reuse the C-02 provenance validator for externally reviewed kinship."""
    from ..relationships.context import build_context
    from ..relationships.inference_models import ConfirmedKinship

    link = ConfirmedKinship.model_validate(link.model_dump())
    build_context(dataset, confirmed_links=(link,))
    return GraphRelation(
        relation_id=link.id,
        revision_id=link.id,
        reviewed_revision_id=link.id,
        subject_id=link.subject_id,
        object_id=link.object_id,
        relationship=link.relationship,
        status="confirmed",
        origin="manual",
        current=dataset.input_status != "stale",
        source_refs=link.source_refs,
        evidence=({"confirmed_kinship": link.model_dump(mode="json")},),
    )


def from_combined_result(result, sources, *, identities=(), relations=(), source_revision):
    """Adapt actual C-03.5 output; search relevance never proves kinship."""
    from genealogy_search.combined import CombinedResult
    from genealogy_search.models import SearchResult

    result = CombinedResult.model_validate(result.model_dump())
    datasets = {}
    evidence = []
    diagnostics = set()
    for item in result.items:
        single = SearchResult(
            items=(item.evidence,), matched_in_pool=1, truncated=False, limit=1, offset=0
        )
        value = from_search_result(single, sources, source_revision=source_revision)
        for dataset in value.datasets:
            key = tuple(v.id for v in dataset.inputs)
            if key in datasets and datasets[key] != dataset:
                raise ValueError("Inconsistent source snapshot during combined read")
            datasets[key] = dataset
        evidence.extend(value.evidence)
        evidence.append({"combined_hit": item.model_dump(mode="json")})
        diagnostics.update(value.diagnostics)
    if result.truncated or result.next_cursor is not None:
        diagnostics.add("SEARCH_PARTIAL: graph covers selected search pages only")
    evidence.append({"combined_result": result.model_dump(mode="json")})
    return GraphInput(
        datasets=tuple(datasets[k] for k in sorted(datasets)),
        identities=identities,
        relations=relations,
        evidence=tuple(evidence),
        diagnostics=tuple(sorted(diagnostics)),
        source_revision=source_revision,
    )
