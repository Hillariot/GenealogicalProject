"""Persist an explicitly confirmed import in the existing evidence and relationship ledgers."""

from dataclasses import dataclass

from genealogy_matching.relationships import ProvenanceRef, RelationshipSpec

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


@dataclass(frozen=True)
class ImportedRelationship:
    subject: str
    target: str
    key: str
    spec: RelationshipSpec
    spans: tuple[tuple[int, int], ...]
    provenance: dict


async def record_genealogy_import(
    session,
    results,
    document,
    page,
    source_version,
    snapshot,
    principal,
    *,
    namespace,
    provenance_key,
    provenance,
    extracted,
    ids,
    relationships,
):
    service = RelationshipService(results.database, results.settings)
    user = await service.actor(session, principal)
    config = f"{namespace}-import-1"
    version_id = stable_id(f"{namespace}-extraction", source_version.id)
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
        provenance_key: {**provenance, "person_ids": ids},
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
    if not relationships:
        return version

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
    for link in relationships:
        spec = link.spec
        endpoints = [ids[link.subject], ids[link.target]]
        if spec.kind in {"spouse", "sibling"}:
            endpoints.sort()
        a, b = endpoints
        event_key = spec.event_id or stable_id(f"{namespace}-family", document.id, link.key)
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
                quote=extracted.request.text[start:end],
                start=start,
                end=end,
            ).model_dump(mode="json")
            for start, end in link.spans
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
        pid = stable_id(f"{namespace}-relation", version_id, link.key, a, b, spec.kind)
        result = {
            "relationship": spec.model_dump(mode="json"),
            "origin": "manual",
            "confidence_percent": None,
            "source_refs": refs,
            "warnings": [],
            "assertion": f"Явная связь из подтверждённого импорта {namespace.upper()}",
            "dependency_ids": sorted([a, b, version.id, source_version.id]),
            "context_sha256": digest(manifest),
            "config_version": config,
            provenance_key: link.provenance,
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
                config_version=config,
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
                kind=spec.kind,
                event_key=event_key,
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
    return version
