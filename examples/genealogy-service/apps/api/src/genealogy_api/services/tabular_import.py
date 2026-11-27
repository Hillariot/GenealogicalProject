"""Map confirmed table rows onto the same source evidence used by GEDCOM."""

import re
from datetime import date
from hashlib import sha256

from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_extraction.core import FactAssertion, PersonMention, SourceRef, Span, Uncertain
from genealogy_matching.relationships import RelationshipSpec

from genealogy_api.services.genealogy_import import ImportedRelationship, record_genealogy_import
from genealogy_api.services.results import stable_id


def _fact_value(field, original):
    value = original
    if field.endswith("_date"):
        match = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", original)
        if match:
            day, month, year = match.groups()
            value = f"{year}-{month}-{day}"
        try:
            if re.fullmatch(r"\d{4}(?:-\d{2})?(?:-\d{2})?", value):
                date.fromisoformat({4: value + "-01-01", 7: value + "-01"}.get(len(value), value))
                return Uncertain(value=value, precision="exact", original=original)
        except ValueError:
            pass
        return Uncertain(value=None, precision="unknown", original=original)
    if field == "sex":
        normalized = {"m": "male", "f": "female", "м": "male", "ж": "female"}
        value = normalized.get(original.casefold(), original)
    return Uncertain(value=value, precision="exact", original=original)


def _extraction(document, page, source_version, plan):
    request = ExtractionRequest(
        document_id=document.id,
        page_id=page.id,
        source_id=document.source_id,
        input_version_id=source_version.id,
        text=plan.text,
        document_type=document.kind,
        page_number=page.page_number,
    )
    mentions, facts, spans = [], [], []
    ids = {}
    for person in plan.people:
        mid = stable_id("tabular-person", document.id, person.source_id)
        ids[person.source_id] = mid
        start, end = person.source.start, person.source.end
        quote = plan.text[start:end]
        ref = SourceRef(
            source_id=document.source_id, document_id=document.id, page_id=page.id, quote=quote
        )
        mentions.append(
            PersonMention(
                id=mid,
                name=Uncertain(value=person.name, precision="exact", original=person.name),
                original_text=person.name,
                source_refs=[ref],
                confidence=1,
            )
        )
        spans.append(Span(entity_id=mid, start=start, end=end))
        for field, value in person.facts.items():
            fid = stable_id("tabular-fact", mid, field)
            facts.append(
                FactAssertion(
                    id=fid,
                    subject_id=mid,
                    predicate=field,
                    value=_fact_value(field, value),
                    source_refs=[ref],
                    confidence=1,
                    depends_on_ids=[mid, source_version.id],
                    basis="Explicitly mapped source column",
                )
            )
            spans.append(Span(entity_id=fid, start=start, end=end))
    return ExtractionResult(
        request=request,
        text_sha256=sha256(plan.text.encode()).hexdigest(),
        mentions=mentions,
        facts=facts,
        spans=spans,
        limitations=[
            "Explicit tabular import. Names are separate source mentions.",
            *plan.warnings,
        ],
    ), ids


async def record_import(
    session, results, document, page, source_version, snapshot, plan, principal
):
    extracted, ids = _extraction(document, page, source_version, plan)
    relationships = [
        ImportedRelationship(
            subject=edge.subject,
            target=edge.target,
            key=stable_id(edge.source.table, edge.source.number),
            spec=RelationshipSpec(
                kind=edge.kind,
                adoption_basis="explicit_adoption"
                if edge.kind == "adoptive_parent"
                else "unspecified",
                event_id=stable_id(
                    "tabular-marriage", document.id, edge.source.start, edge.subject, edge.target
                )
                if edge.kind == "spouse"
                else None,
            ),
            spans=((edge.source.start, edge.source.end),),
            provenance=edge.source.location(),
        )
        for edge in plan.relations
    ]
    await record_genealogy_import(
        session,
        results,
        document,
        page,
        source_version,
        snapshot,
        principal,
        namespace=plan.format,
        provenance_key="tabular",
        provenance={
            "format": plan.format,
            "original_sha256": plan.digest,
            "mapping": plan.mapping.model_dump(),
            "people_rows": {person.source_id: person.source.location() for person in plan.people},
        },
        extracted=extracted,
        ids=ids,
        relationships=relationships,
    )
