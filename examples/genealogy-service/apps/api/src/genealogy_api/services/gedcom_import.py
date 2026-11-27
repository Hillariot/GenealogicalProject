"""Map a confirmed GEDCOM snapshot to existing evidence and relationship records."""

import re
from datetime import date
from hashlib import sha256

from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_extraction.core import FactAssertion, PersonMention, SourceRef, Span, Uncertain
from genealogy_matching.models import HistoricalDate
from genealogy_matching.relationships import ProvenanceRef, RelationshipSpec

from genealogy_api.gedcom import _EVENTS, person_name, value
from genealogy_api.models import (
    RelationDecision,
    RelationDependency,
    RelationProposal,
    RelationRevision,
    RelationRun,
    StoredFile,
)
from genealogy_api.repositories.queue import QueueRepository
from genealogy_api.schemas.relationships import RelationDecisionRequest
from genealogy_api.services.matches import digest
from genealogy_api.services.relationships import RelationshipService
from genealogy_api.services.results import stable_id

_MONTHS = {
    month: number
    for number, month in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)
}
_CONFIG = "gedcom-import-1"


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
    service = RelationshipService(results.database, results.settings)
    user = await service.actor(session, principal)
    extracted, ids = _extraction(document, page, source_version, gedcom)
    version_id = stable_id("gedcom-extraction", source_version.id)
    payload = {
        "schema_version": "1.0",
        "stage": "extraction",
        "document_id": document.id,
        "page_id": page.id,
        "artifact_version_id": version_id,
        "input_version_id": source_version.id,
        "data": extracted.model_dump(mode="json"),
        "page_snapshot": {
            "page_number": page.page_number,
            "archive_sheet": page.archive_sheet,
            "scan_number": page.scan_number,
            "document_description": document.description,
        },
        "source_snapshot": snapshot,
        "gedcom": {"version": gedcom.version, "original_sha256": gedcom.digest, "person_ids": ids},
    }
    version = await results._record(
        session,
        version_id,
        document.id,
        page.id,
        "extraction",
        payload,
        parent_id=source_version.id,
        author_id=user.id,
    )
    if not gedcom.links:
        return

    extraction_file = await session.get(StoredFile, version.file_id)
    snapshot_sha = digest(snapshot)
    pages = await service.snapshot(session, [page.id])
    now = await QueueRepository(session).now()
    rows = {
        model: []
        for model in (
            RelationRun,
            RelationProposal,
            RelationRevision,
            RelationDependency,
            RelationDecision,
        )
    }
    for link in gedcom.links:
        endpoints = [ids[link.subject], ids[link.target]]
        if link.kind == "spouse":
            endpoints.sort()
        a, b = endpoints
        family_key = stable_id("gedcom-family", document.id, link.family_id)
        spec = RelationshipSpec(
            kind=link.kind,
            parentage="biological" if link.qualifier == "birth" else "unknown",
            adoption_basis="explicit_adoption" if link.kind == "adoptive_parent" else "unspecified",
            marital_status="former" if link.former else "unspecified",
            event_id=family_key if link.kind == "spouse" else None,
            date=_historical_date(link.date),
        )
        refs = [
            ProvenanceRef(
                source_id=document.source_id,
                document_id=document.id,
                page_id=page.id,
                input_version_id=source_version.id,
                text_sha256=extracted.text_sha256,
                extraction_version_id=version_id,
                artifact_sha256=extraction_file.sha256,
                mention_ids=tuple(endpoints),
                quote=gedcom.text[node.start : node.end],
                start=node.start,
                end=node.end,
            ).model_dump(mode="json")
            for node in link.evidence
        ]
        for ref in refs:
            ref.update(
                source_snapshot_sha256=snapshot_sha,
                archive_description=snapshot["archive_description"],
                text_url=f"/api/v1/documents/{document.id}/results/{source_version.id}",
                extraction_url=f"/api/v1/documents/{document.id}/results/{version_id}",
            )
        manifest = {
            "pages": pages,
            "mention_ids": sorted(endpoints),
            "match_decisions": [],
            "confirmed_decisions": {},
        }
        pid = stable_id("gedcom-relation", version_id, link.family_id, a, b, link.kind)
        result = {
            "relationship": spec.model_dump(mode="json"),
            "origin": "manual",
            "confidence_percent": None,
            "source_refs": refs,
            "warnings": [],
            "assertion": "Явная связь из подтверждённого импорта GEDCOM",
            "dependency_ids": sorted([a, b, version.id, source_version.id]),
            "context_sha256": digest(manifest),
            "config_version": _CONFIG,
            "gedcom": {"family_id": link.family_id, "place": link.place},
        }
        run_fp = digest([pid, manifest, result])
        run_id = stable_id("relation-run", run_fp)
        revision_fp = digest([run_fp, result])
        revision_id = stable_id("relation-revision", pid, revision_fp)
        decision = RelationDecisionRequest(
            revision_id=revision_id,
            expected_decision_version=0,
            request_id=pid,
            action="confirm",
            reason=result["assertion"],
        )
        rows[RelationRun].append(
            RelationRun(
                id=run_id,
                document_id=document.id,
                fingerprint=run_fp,
                context_sha256=digest(manifest),
                config_version=_CONFIG,
                manifest=manifest,
                result=result,
                created_at=now,
            )
        )
        rows[RelationProposal].append(
            RelationProposal(
                id=pid,
                subject_id=a,
                object_id=b,
                kind=link.kind,
                event_key=family_key,
                origin="manual",
                author_id=user.id,
                status="confirmed",
                decision_version=1,
            )
        )
        rows[RelationRevision].append(
            RelationRevision(
                id=revision_id,
                proposal_id=pid,
                run_id=run_id,
                revision=1,
                fingerprint=revision_fp,
                result=result,
            )
        )
        rows[RelationDependency].append(
            RelationDependency(
                revision_id=revision_id,
                page_id=page.id,
                extraction_id=version.id,
                text_id=source_version.id,
                fingerprint=digest(pages[page.id]),
            )
        )
        rows[RelationDecision].append(
            RelationDecision(
                id=stable_id("relation-decision", user.id, pid),
                proposal_id=pid,
                revision_id=revision_id,
                decision_version=1,
                reviewer_id=user.id,
                request_id=pid,
                request_sha256=digest([pid, decision.model_dump(mode="json")]),
                action="confirm",
                previous_status="proposed",
                reason=result["assertion"],
            )
        )
    for batch in rows.values():
        session.add_all(batch)
        await session.flush()
