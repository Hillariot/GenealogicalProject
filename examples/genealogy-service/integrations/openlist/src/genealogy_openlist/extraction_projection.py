"""Explicit in-memory C-01 and shared-schema projections; no local database writes."""

from genealogy_matching.models import (
    EvidenceSpan,
    Fact,
    MatchingDataset,
    Mention,
    SourceRef,
    TextVersion,
    UncertainValue,
)

from .extraction_models import OpenListExtraction


def source_snapshot(extraction: OpenListExtraction) -> dict:
    record = extraction.record
    return {
        "id": record.source.source_id,
        "kind": "openlist",
        "title": f"{extraction.source_name}: {record.source.title}",
        "url": str(record.source.url),
        "archive_description": dict.fromkeys(
            ("repository", "fond", "inventory", "file", "sheets", "description")
        ),
        "original_text": record.content,
    }


def to_matching_dataset(extraction: OpenListExtraction) -> MatchingDataset:
    extraction = OpenListExtraction.model_validate(extraction.model_dump())
    record = extraction.record
    # Namespaced external document/version IDs; these do not assert local DB rows exist.
    page_id = record.source.source_id
    version_id = f"{page_id}:r{record.revision_id}:{record.content_sha256}"
    version = TextVersion(
        id=version_id,
        source_id=page_id,
        document_id=page_id,
        page_id=page_id,
        sha256=record.content_sha256,
        text=record.content,
    )
    snapshot = source_snapshot(extraction)
    if extraction.classification != "person":
        return MatchingDataset(
            inputs=(version,),
            mentions=(),
            source_snapshot=snapshot,
            limitations=extraction.issues,
        )
    template_quote = record.content[extraction.template_start : extraction.template_end]
    reference = SourceRef(
        source_id=page_id, document_id=page_id, page_id=page_id, quote=template_quote
    )
    full_names = [
        a.value
        for a in record.assertions
        if a.predicate == "full_name" and a.value.precision == "exact"
    ]
    name = UncertainValue()
    if len(full_names) == 1:
        supplied = full_names[0]
        # C's name normalizer consumes text, not wikitext. Exact raw markup
        # remains in the corresponding Fact and SourceRef instead.
        literal = supplied.original
        name = UncertainValue(
            value=supplied.value,
            precision=supplied.precision,
            original=literal if literal == supplied.value else None,
        )
    mention = Mention(
        id=f"{version_id}:mention",
        name=name,
        original_text=template_quote,
        parts=extraction.name_parts,
        source_refs=(reference,),
        input_version_ids=(version_id,),
    )
    facts = []
    spans = [
        EvidenceSpan(
            entity_id=mention.id,
            input_version_id=version_id,
            start=extraction.template_start,
            end=extraction.template_end,
        )
    ]
    field_spans = {f.assertion_id: (f.start, f.end) for f in extraction.fields if f.assertion_id}
    field_spans.update(
        {
            f"{version_id}:section:{i}": (section.start, section.end)
            for i, section in enumerate(extraction.sections)
        }
    )
    for assertion in record.assertions:
        value = assertion.value.model_dump()
        calendar = value.pop("calendar", "unknown")
        facts.append(
            Fact(
                id=assertion.id,
                subject_id=mention.id,
                predicate=assertion.predicate,
                value=UncertainValue(**value),
                calendar=calendar,
                source_refs=(
                    SourceRef(
                        source_id=page_id,
                        document_id=page_id,
                        page_id=page_id,
                        quote=assertion.quote,
                    ),
                ),
                basis="Literal OpenList source field; unreviewed extraction, not identity evidence",
                contradicts_ids=assertion.contradicts_ids,
                depends_on_ids=(mention.id, version_id),
            )
        )
        at, end = field_spans.get(assertion.id, (None, None))
        if at is None:
            at = record.content.find(assertion.quote)
            end = at + len(assertion.quote)
        spans.append(
            EvidenceSpan(entity_id=assertion.id, input_version_id=version_id, start=at, end=end)
        )
    return MatchingDataset(
        inputs=(version,),
        mentions=(mention,),
        facts=tuple(facts),
        spans=tuple(spans),
        source_snapshot=snapshot,
        limitations=extraction.issues,
    )


def to_shared_components(extraction: OpenListExtraction) -> dict:
    """Project exact fields accepted by unchanged Source/PersonMention/FactAssertion schemas."""
    dataset = to_matching_dataset(extraction)
    mention_keys = ("id", "person_id", "name", "original_text", "source_refs", "confidence")
    fact_keys = (
        "id",
        "subject_id",
        "subject_kind",
        "predicate",
        "value",
        "source_refs",
        "confidence",
        "basis",
        "status",
        "contradicts_ids",
        "depends_on_ids",
        "revision",
    )
    return {
        "source": source_snapshot(extraction),
        "mentions": [
            {key: mention.model_dump(mode="json")[key] for key in mention_keys}
            for mention in dataset.mentions
        ],
        "facts": [
            {key: fact.model_dump(mode="json")[key] for key in fact_keys} for fact in dataset.facts
        ],
    }
