"""Map a confirmed GEDCOM snapshot to existing evidence and relationship records."""

import re
from datetime import date
from hashlib import sha256

from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_extraction.core import FactAssertion, PersonMention, SourceRef, Span, Uncertain
from genealogy_matching.models import HistoricalDate
from genealogy_matching.relationships import RelationshipSpec

from genealogy_api.gedcom import _EVENTS, person_name, value
from genealogy_api.services.genealogy_import import ImportedRelationship, record_genealogy_import
from genealogy_api.services.results import stable_id

_MONTHS = {
    month: number
    for number, month in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)
}


def _date_part(raw: str) -> str | None:
    match = re.fullmatch(r"(?:(?:([0-9]{1,2}) )?([A-Z]{3}) )?([0-9]{1,4})", raw)
    if not match:
        return None
    d, month, y = match.groups()
    year = int(y)
    if not 1 <= year <= 9999 or (month and month not in _MONTHS):
        return None
    if month:
        m = _MONTHS[month]
        if d:
            try:
                return date(year, m, int(d)).isoformat()
            except ValueError:
                return None
        return f"{year:04d}-{m:02d}"
    return f"{year:04d}"


def _historical_date(raw: str | None) -> HistoricalDate:
    if raw:
        upper = raw.upper()
        interval = re.fullmatch(r"(?:BET (.+) AND (.+)|FROM (.+) TO (.+))", upper)
        if interval:
            start, end = map(_date_part, (part for part in interval.groups() if part))
            if start and end and start <= end:
                return HistoricalDate(precision="range", earliest=start, latest=end, original=raw)
        approximate = upper.startswith(("ABT ", "EST ", "CAL "))
        normalized = _date_part(upper[4:] if approximate else upper)
        if normalized:
            return HistoricalDate(
                value=normalized,
                precision="approximate" if approximate else "exact",
                original=raw,
            )
    return HistoricalDate(original=raw)


def _extraction(document, page, source_version, gedcom):
    text = gedcom.text
    request = ExtractionRequest(
        document_id=document.id,
        page_id=page.id,
        source_id=document.source_id,
        input_version_id=source_version.id,
        text=text,
        document_type=document.kind,
        page_number=page.page_number,
    )
    mentions, facts, spans = [], [], []
    ids = {xref: stable_id("gedcom-person", document.id, xref) for xref in gedcom.people}

    def reference(entity_id, line):
        spans.append(Span(entity_id=entity_id, start=line.start, end=line.end))
        return SourceRef(
            source_id=document.source_id,
            document_id=document.id,
            page_id=page.id,
            quote=text[line.start : line.end],
        )

    def fact(mid, predicate, uncertain, line):
        fid = stable_id("gedcom-fact", mid, predicate, line.start)
        facts.append(
            FactAssertion(
                id=fid,
                subject_id=mid,
                predicate=predicate,
                value=uncertain,
                source_refs=[reference(fid, line)],
                confidence=1,
                depends_on_ids=[mid, source_version.id],
                basis="Explicit GEDCOM record",
            )
        )

    for xref, person in gedcom.people.items():
        mid = ids[xref]
        name_line = person.first("NAME") or person
        name = person_name(person)
        ref = reference(mid, name_line)
        mentions.append(
            PersonMention(
                id=mid,
                name=Uncertain(
                    value=name,
                    precision="exact" if name else "unknown",
                    original=(name_line.value.strip() or None) if name else None,
                ),
                original_text=ref.quote,
                source_refs=[ref],
                confidence=1,
            )
        )
        fact(mid, "gedcom_xref", Uncertain(value=xref, precision="exact", original=xref), person)
        for node in person.children:
            if node.tag == "SEX" and (sex := value(node)) in {"M", "F"}:
                fact(
                    mid,
                    "sex",
                    Uncertain(
                        value="male" if sex == "M" else "female", precision="exact", original=sex
                    ),
                    node,
                )
            if event := _EVENTS.get(node.tag):
                for item in node.all("DATE"):
                    parsed_date = _historical_date(value(item))
                    fact(
                        mid,
                        event + "_date",
                        Uncertain.model_validate(
                            parsed_date.model_dump(exclude={"calendar"}),
                        ),
                        item,
                    )
                for item in node.all("PLAC"):
                    if place := value(item):
                        fact(
                            mid,
                            "residence" if event == "residence" else event + "_place",
                            Uncertain(value=place, precision="exact", original=place),
                            item,
                        )

    parsed = ExtractionResult(
        request=request,
        text_sha256=sha256(text.encode()).hexdigest(),
        mentions=mentions,
        facts=facts,
        spans=spans,
        limitations=[
            "Source: confirmed GEDCOM import. Names are unmerged source mentions.",
            *gedcom.warnings,
        ],
    )
    return parsed, ids


async def record_import(
    session, results, document, page, source_version, snapshot, gedcom, principal
):
    extracted, ids = _extraction(document, page, source_version, gedcom)
    relationships = []
    for link in gedcom.links:
        family_key = stable_id("gedcom-family", document.id, link.family_id)
        spec = RelationshipSpec(
            kind=link.kind,
            parentage="biological" if link.qualifier == "birth" else "unknown",
            adoption_basis="explicit_adoption" if link.kind == "adoptive_parent" else "unspecified",
            marital_status="former" if link.former else "unspecified",
            event_id=family_key if link.kind == "spouse" else None,
            date=_historical_date(link.date),
        )
        relationships.append(
            ImportedRelationship(
                subject=link.subject,
                target=link.target,
                key=link.family_id,
                spec=spec,
                spans=tuple((node.start, node.end) for node in link.evidence),
                provenance={"family_id": link.family_id, "place": link.place},
            )
        )
    await record_genealogy_import(
        session,
        results,
        document,
        page,
        source_version,
        snapshot,
        principal,
        namespace="gedcom",
        provenance_key="gedcom",
        provenance={"version": gedcom.version, "original_sha256": gedcom.digest},
        extracted=extracted,
        ids=ids,
        relationships=relationships,
    )
