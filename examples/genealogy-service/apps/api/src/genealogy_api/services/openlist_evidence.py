"""Project only selected assertions into the existing versioned extraction contract."""

from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_extraction.core import FactAssertion, PersonMention, SourceRef, Span, Uncertain
from genealogy_openlist.extraction_projection import to_matching_dataset

from genealogy_api.services.results import stable_id

NAME_PARTS = ("surname", "given_name", "patronymic")


def selected_name(assertions):
    names = {
        a.value.value
        for a in assertions
        if a.predicate == "full_name" and a.value.precision == "exact"
    }
    if not names:
        parts = []
        for predicate in NAME_PARTS:
            values = {
                a.value.value
                for a in assertions
                if a.predicate == predicate and a.value.precision == "exact"
            }
            if len(values) > 1:
                return Uncertain(value=None, precision="unknown")
            parts.extend(values)
        if parts:
            names.add(" ".join(parts))
    name = next(iter(names)) if len(names) == 1 else None
    return Uncertain(value=name, precision="exact" if name else "unknown")


def extraction(card, document, page, version, selected):
    record = card.record
    dataset = to_matching_dataset(card)
    external_mention = dataset.mentions[0]
    mention_id = stable_id("openlist-mention", document.id)
    fact_ids = {a.id: stable_id("openlist-fact", mention_id, a.id) for a in selected}
    span_index = {span.entity_id: span for span in dataset.spans}
    spans = []

    def ref(entity_id, external_id):
        span = span_index[external_id]
        spans.append(Span(entity_id=entity_id, start=span.start, end=span.end))
        return SourceRef(
            source_id=document.source_id,
            document_id=document.id,
            page_id=page.id,
            quote=record.content[span.start : span.end],
        )

    evidence = ref(mention_id, external_mention.id)
    mention = PersonMention(
        id=mention_id,
        name=selected_name(selected),
        original_text=evidence.quote,
        source_refs=[evidence],
    )
    facts = [
        FactAssertion(
            id=fact_ids[a.id],
            subject_id=mention_id,
            predicate=a.predicate,
            value=Uncertain.model_validate(a.value.model_dump(exclude={"calendar"})),
            source_refs=[ref(fact_ids[a.id], a.id)],
            basis="Explicit researcher import from a verified Open List revision",
            contradicts_ids=[fact_ids[other] for other in a.contradicts_ids if other in fact_ids],
            depends_on_ids=[mention_id, version.id],
        )
        for a in selected
    ]
    return (
        ExtractionResult(
            request=ExtractionRequest(
                document_id=document.id,
                page_id=page.id,
                source_id=document.source_id,
                input_version_id=version.id,
                text=record.content,
                document_type=document.kind,
                page_number=page.page_number,
            ),
            text_sha256=record.content_sha256,
            mentions=[mention],
            facts=facts,
            spans=spans,
            limitations=[
                "Selected Open List evidence stored as a separate source mention.",
                *card.issues,
            ],
        ),
        mention_id,
        fact_ids,
    )
