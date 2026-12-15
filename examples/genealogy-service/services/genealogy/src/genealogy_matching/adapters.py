"""Explicit, offline adapters for B-03 and A-01.6 result DTOs."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from pydantic import TypeAdapter

from .models import EvidenceSpan, Fact, Identifier, MatchingDataset, Mention, TextVersion

if TYPE_CHECKING:
    from genealogy_extraction import ExtractionResult


def _prose_units(result):
    from genealogy_extraction.qwen_extraction import (
        PROSE_WINDOW_PREFIX,
        narrative_units,
        prose_scope,
    )
    from genealogy_extraction.segmentation import record_units

    request = result.request
    if request.document_type == "newspaper" or request.structure is not None:
        return []
    markers = [s for s in result.limitations if s.startswith(PROSE_WINDOW_PREFIX)]
    if not markers:
        if result.records or request.document_type not in {None, "other"}:
            return []
        units = record_units(request)
        return units if len(units) == 1 and units[0].part is None else []
    # The stored window size permits reconstruction only. No supplied span
    # or label is trusted to override a column, header or archival boundary.
    size = markers[0].removeprefix(PROSE_WINDOW_PREFIX)
    if len(markers) != 1 or not (
        size.isascii() and size.isdigit() and len(size) <= 4 and 180 <= int(size) <= 3200
    ):
        return []
    return [u for u in narrative_units(request, int(size)) if prose_scope(request, u)]


def _proves_prose_relation(request, fact, span, subject, target, mentions, spans, units):
    """No archival record wrapper is emitted for ordinary continuous text."""
    from genealogy_extraction.core import identifier
    from genealogy_extraction.qwen_evidence import EvidenceError, RecordProof, source_ref
    from genealogy_extraction.qwen_extraction import ModelFact, project_fact

    quote = request.text[span.start : span.end]
    if fact.source_refs != [source_ref(request, quote)]:
        return False
    covering = [
        unit
        for unit in units
        if any(low <= span.start < span.end <= high for low, high in unit.ranges)
    ]
    if len(covering) != 1:
        return False
    unit = covering[0]
    for mid in (subject, target):
        anchor = spans[mid]
        if (
            mid != identifier(request, "person", anchor.start, anchor.end)
            or mentions[mid].original_text != request.text[anchor.start : anchor.end]
            or mentions[mid].source_refs != [source_ref(request, mentions[mid].original_text)]
        ):
            return False
    item = ModelFact(
        subject=subject,
        related=target,
        predicate=fact.predicate,
        value=fact.value.value,
        quote=quote[:1500],
    )
    proof = RecordProof(request, unit, {mid: spans[mid] for mid in mentions})
    try:
        # Projection can legitimately expand the final evidence; verify the
        # source again instead of inferring an ID from the relative's name.
        _, (verified, projected_span) = project_fact(
            request, unit, item, mentions[subject], mentions[target], proof, span.start, span.end
        )
        return (
            projected_span == span
            and verified.id == fact.id
            and verified.value == fact.value
            and set(verified.depends_on_ids) == set(fact.depends_on_ids)
        )
    except EvidenceError:
        return False


def from_extraction(
    result: "ExtractionResult | Mapping[str, Any]",
    *,
    extraction_version_id: str | None = None,
    status: Literal["available", "stale"] = "available",
) -> MatchingDataset:
    # Optional dependency: normalization and C models do not import B, FastAPI or SQLAlchemy.
    from genealogy_extraction import ExtractionResult

    data = result.model_dump(mode="json") if isinstance(result, ExtractionResult) else dict(result)
    parsed = ExtractionResult.model_validate(data)
    req = parsed.request
    version = TextVersion(
        id=req.input_version_id,
        sha256=parsed.text_sha256,
        text=req.text,
        source_id=req.source_id,
        document_id=req.document_id,
        page_id=req.page_id,
    )
    mentions = tuple(
        Mention(
            **m.model_dump(exclude={"source_refs"}),
            source_refs=tuple(r.model_dump() for r in m.source_refs),
            input_version_ids=(version.id,),
        )
        for m in parsed.mentions
    )
    facts = []
    mention_by_id = {m.id: m for m in parsed.mentions}
    spans = {s.entity_id: s for s in parsed.spans}
    from genealogy_extraction.semantic import MODE, verified_semantic_relations

    semantic_windows = {}
    bound = {}
    if MODE in parsed.limitations:
        windows = tuple(
            review.semantic_window.model_dump(mode="json")
            for review in parsed.reviews
            if review.semantic_window is not None
        )
        semantic_windows[req.input_version_id] = windows
        bound = verified_semantic_relations(
            req, windows, mention_by_id, {fact.id: fact for fact in parsed.facts}, spans
        )

    prose_units = None
    archived = {mid for record in parsed.records for mid in record.mention_ids}
    for fact in parsed.facts:
        data = fact.model_dump()
        # EXT-04 explicitly records the target occurrence as a dependency. Never
        # interpret a name value as an ID or search/fuzzy-match a relative by name.
        targets = set(fact.depends_on_ids).intersection(mention_by_id) - {fact.subject_id}
        if semantic_windows:
            data["related_mention_id"] = bound.get(fact.id)
        elif (
            fact.predicate in {"father", "mother", "parent", "child", "spouse"}
            and len(targets) == 1
        ):
            target = targets.pop()
            scope = [r for r in parsed.records if {fact.subject_id, target} <= set(r.mention_ids)]
            span = spans[fact.id]
            if not scope and prose_units is None:
                prose_units = _prose_units(parsed)
            if (
                fact.value.value == mention_by_id[target].name.original
                and all(
                    span.start <= spans[mid].start < spans[mid].end <= span.end
                    for mid in (fact.subject_id, target)
                )
                and (
                    len(scope) == 1
                    or not scope
                    and not {fact.subject_id, target} & archived
                    and _proves_prose_relation(
                        req, fact, span, fact.subject_id, target, mention_by_id, spans, prose_units
                    )
                )
            ):
                data["related_mention_id"] = target
        facts.append(Fact.model_validate(data))
    return MatchingDataset(
        inputs=(version,),
        mentions=mentions,
        facts=tuple(facts),
        spans=tuple(
            EvidenceSpan(**s.model_dump(), input_version_id=version.id) for s in parsed.spans
        ),
        extraction_version_id=extraction_version_id,
        input_status=status,
        semantic_windows=semantic_windows,
        limitations=(f"B-03 extractor: {parsed.extractor}", *parsed.limitations),
    )


def from_artifact(
    artifact: Mapping[str, Any], *, status: Literal["available", "stale"] = "available"
) -> MatchingDataset:
    """Consume GET /documents/{id}/results/{version_id}, not a raw storage file.

    artifact.sha256 describes stored envelope bytes, which the API has checked.
    The public projection can differ from those bytes. Do not recompute this SHA
    over public JSON. TextVersion.sha256 is independently verified against text.
    """
    payload = artifact["payload"]
    if (
        artifact["kind"] != "extraction"
        or payload["stage"] != "extraction"
        or payload["schema_version"] != "1.0"
    ):
        raise ValueError("Expected a version 1.0 extraction artifact")
    result = from_extraction(payload["data"], extraction_version_id=artifact["id"], status=status)
    version = result.inputs[0]
    if (
        artifact["id"] != payload["artifact_version_id"]
        or artifact["document_id"] != payload["document_id"]
        or artifact["document_id"] != version.document_id
        or artifact["page_id"] != payload["page_id"]
        or artifact["page_id"] != version.page_id
        or artifact["parent_version_id"] != payload["input_version_id"]
        or artifact["parent_version_id"] != version.id
    ):
        raise ValueError("Artifact identifiers do not match extraction input")
    source = payload["source_snapshot"]
    if source["id"] != version.source_id or source["original_text"] != version.text:
        raise ValueError("Artifact source snapshot differs")
    return MatchingDataset.model_validate(
        {
            **result.model_dump(),
            "artifact_sha256": artifact["sha256"],
            "source_snapshot": source,
        }
    )


def from_structured(
    response: Mapping[str, Any],
    *,
    artifacts: Mapping[str, Mapping[str, Any]],
    allow_stale: bool = False,
) -> tuple[MatchingDataset, ...]:
    """Join a structured projection with explicitly supplied extraction DTOs.

    No HTTP call is made. Not-extracted pages have no C records. Stale data needs
    explicit opt-in and retains its original version and stale status.
    """
    if response["schema_version"] != "1.0":
        raise ValueError("Unsupported structured schema")
    TypeAdapter(Identifier).validate_python(response["document_id"])
    results = []
    seen_pages = set()
    seen_ids = set()
    for page in response["pages"]:
        page_id = page["page_id"]
        TypeAdapter(Identifier).validate_python(page_id)
        if page_id in seen_pages:
            raise ValueError("Duplicate structured page")
        seen_pages.add(page_id)
        status = page["status"]
        if status == "not_extracted":
            if (
                page.get("mentions")
                or page.get("facts")
                or page.get("artifact_version_id")
                or page.get("input_version_id")
            ):
                raise ValueError("Not-extracted page contains extraction data")
            continue
        if status not in {"available", "stale"}:
            raise ValueError("Unsupported structured status")
        if status == "stale" and not allow_stale:
            raise ValueError("Stale extraction requires explicit allow_stale")
        artifact_id = page["artifact_version_id"]
        if artifact_id not in artifacts:
            raise ValueError(
                "Structured projection needs its extraction artifact and text checksum"
            )
        dataset = from_artifact(artifacts[artifact_id], status=status)
        version = dataset.inputs[0]
        if (
            dataset.extraction_version_id != artifact_id
            or version.document_id != response["document_id"]
            or version.page_id != page_id
            or version.id != page["input_version_id"]
            or page["page"]["id"] != page_id
            or page["page"]["document_id"] != version.document_id
            or page["page"]["original_text"] != version.text
            or page["source"] != dataset.source_snapshot
            or page["mentions"] != artifacts[artifact_id]["payload"]["data"]["mentions"]
            or page["facts"] != artifacts[artifact_id]["payload"]["data"]["facts"]
        ):
            raise ValueError("Structured page differs from immutable extraction artifact")
        ids = {e.id for e in (*dataset.inputs, *dataset.mentions, *dataset.facts)}
        if seen_ids.intersection(ids):
            raise ValueError("Input or entity ID reused across pages")
        seen_ids.update(ids)
        results.append(dataset)
    return tuple(results)
