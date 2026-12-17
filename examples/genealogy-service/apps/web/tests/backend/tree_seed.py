"""Synthetic scale fixture, restricted to the disposable web test directory.

Seeds immutable test records; does not execute or replace kinship inference.
The actual app, read APIs, access checks, SQL and graph renderer remain real.
"""

import argparse
import asyncio
import json

from fixture import database, seed_ocr, test_root
from genealogy_api.config import Settings
from genealogy_api.models import (
    Document,
    MatchingRecord,
    RelationDependency,
    RelationProposal,
    RelationRevision,
    RelationRun,
)
from genealogy_api.services.matches import MatchingService, digest
from genealogy_api.services.relationships import RelationshipService
from genealogy_api.services.results import stable_id
from sqlalchemy import select


async def seed(root, document_id):
    alphabet = "абвгдежзиклмнопрстуфхцчшэюя"
    names = [
        "Тестов"
        + alphabet[i // len(alphabet) ** 2]
        + alphabet[(i // len(alphabet)) % len(alphabet)]
        + alphabet[i % len(alphabet)]
        + " Иван Петрович"
        for i in range(1000)
    ]
    await seed_ocr(root, document_id, synthetic_text="\n".join(name + "." for name in names))
    db = database(root)
    settings = Settings(
        _env_file=None,
        auth_cookie_secure=False,
        postgres_password="unused-test-only",
        file_storage_root=root / "originals",
        result_storage_root=root / "results",
        processing_enabled=False,
        auto_process_uploads=False,
        auto_relationship_inference=False,
    )
    matching = MatchingService(db, settings)
    service = RelationshipService(db, settings)
    try:
        cursor = ""
        while True:
            result = await matching.index(cursor)
            cursor = result.get("next_after_page_id")
            if not cursor:
                break
        async with db.transaction() as session:
            records = list(
                await session.scalars(
                    select(MatchingRecord)
                    .where(MatchingRecord.document_id == document_id)
                    .order_by(MatchingRecord.id)
                )
            )
            if len(records) != 1000:
                raise ValueError(
                    f"Scale fixture requires exactly 1000 extracted records, got {len(records)}"
                )
            document = await session.get(Document, document_id)
            mids = [record.mention_id for record in records]
            manifest = {
                "pages": await service.snapshot(
                    session, sorted({record.page_id for record in records})
                ),
                "mention_ids": mids,
                "match_decisions": await service.match_state(session, mids),
                "confirmed_decisions": {},
            }
            fingerprint = digest(["synthetic-tree-scale-only", document_id, manifest])
            run = RelationRun(
                id=stable_id("synthetic-scale-run", fingerprint),
                document_id=document_id,
                fingerprint=fingerprint,
                context_sha256=digest(manifest),
                config_version="synthetic-web-scale-only",
                manifest=manifest,
                result={"synthetic": True},
            )
            session.add(run)
            await session.flush()
            proposals, revisions, dependencies = [], [], []
            for index in range(1, 1000):
                source = records[0 if index < 3 else (index - 1) // 2]
                target = records[index]
                kind = "spouse" if index < 3 else "parent"
                if kind == "spouse" and source.mention_id > target.mention_id:
                    source, target = target, source
                spec = {
                    "kind": kind,
                    "parentage": "unknown",
                    "adoption_basis": "unspecified",
                    "marital_status": "unspecified",
                }
                pid = stable_id("synthetic-scale-edge", document_id, index)
                rid = stable_id("synthetic-scale-revision", pid)

                def label(record):
                    return record.prepared["record"]["mention"]["name"]["value"]

                page = manifest["pages"][source.page_id]
                ref = {
                    "document_id": document_id,
                    "page_id": source.page_id,
                    "source_id": document.source_id,
                    "quote": label(source),
                    "input_version_id": page["text_id"],
                    "extraction_version_id": page["extraction_id"],
                }
                data = {
                    "subject": {"label": label(source)},
                    "object": {"label": label(target)},
                    "relationship": spec,
                    "confidence_percent": 80,
                    "source_refs": [ref],
                    "synthetic": True,
                    "warnings": ["Synthetic UI scale fixture; not an inference result"],
                }
                proposals.append(
                    RelationProposal(
                        id=pid,
                        subject_id=source.mention_id,
                        object_id=target.mention_id,
                        kind=kind,
                        event_key=str(index) if kind == "spouse" else "",
                        origin="automatic",
                        status="proposed",
                        decision_version=0,
                    )
                )
                revisions.append(
                    RelationRevision(
                        id=rid,
                        proposal_id=pid,
                        run_id=run.id,
                        revision=1,
                        fingerprint=digest(data),
                        confidence=80,
                        result=data,
                    )
                )
                dependencies.append(
                    RelationDependency(
                        revision_id=rid,
                        page_id=source.page_id,
                        extraction_id=page["extraction_id"],
                        text_id=page["text_id"],
                        fingerprint=digest(page),
                    )
                )
            session.add_all(proposals)
            await session.flush()
            session.add_all(revisions)
            await session.flush()
            session.add_all(dependencies)
        return {
            "synthetic": True,
            "document_id": document_id,
            "participant_id": mids[0],
            "people": 1000,
            "edges": 999,
        }
    finally:
        await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("document_id")
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(
                seed(test_root(args.root), args.document_id), loop_factory=asyncio.SelectorEventLoop
            )
        ),
        flush=True,
    )
