"""Rebuildable search projection using the existing artifact ledger and transaction locks."""

import copy
import hashlib
import json
from dataclasses import dataclass

from genealogy_search.indexing import INDEX_VERSION, chunks, mention_rows
from sqlalchemy import delete, func, literal_column, select

from genealogy_api.models import (
    ArchiveReference,
    ArtifactVersion,
    Document,
    DocumentPage,
    SearchBackfill,
    SearchMentionIndex,
    SearchPageIndex,
    SearchTextChunk,
)
from genealogy_api.services.results import current_extraction, current_text_version, text_of

MAX_CORRECTIONS = 1000


def digest(data):
    return hashlib.sha256(
        json.dumps(
            data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def vector(session, value):
    if session.bind.dialect.name == "postgresql":
        return func.to_tsvector(literal_column("'simple'::regconfig"), value)
    return value


async def refresh_page(session, page_id, results):
    # Same document lock as result publication. Re-read heads only AFTER acquiring it.
    if session.bind.dialect.name == "postgresql":
        from sqlalchemy import text

        await session.execute(text("SET LOCAL statement_timeout = '10000ms'"))
        await session.execute(text("SET LOCAL lock_timeout = '3000ms'"))
    page = await session.get(DocumentPage, page_id)
    if page is None:
        raise KeyError(page_id)
    document = await session.scalar(
        select(Document)
        .where(Document.id == page.document_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    # Discard any pre-lock ORM cache of mutable page/source metadata.
    page = await session.get(DocumentPage, page_id, populate_existing=True)
    archive = await session.scalar(
        select(ArchiveReference)
        .where(ArchiveReference.document_id == document.id)
        .execution_options(populate_existing=True)
    )
    metadata = dict(
        document_type=document.kind,
        title=document.title,
        description=document.description,
        source_id=document.source_id,
        page_number=page.page_number,
        archive_sheet=page.archive_sheet,
        scan_number=page.scan_number,
        original_file_id=page.original_file_id,
        archive={
            k: getattr(archive, k, None)
            for k in ("repository", "fond", "inventory", "file", "sheets", "description")
        },
    )
    text_version = await current_text_version(session, page_id)
    extraction = None
    text_value, input_sha, extraction_sha = None, None, None
    mentions, facts, corrections = [], [], []
    if text_version:
        _, text_file, payload = await results._load(session, text_version.id, document.id)
        text_value = text_of(payload)
        if text_value is None:
            raise ValueError("Current input has no text")
        input_sha = text_file.sha256
        metadata["text_sha256"] = hashlib.sha256(text_value.encode()).hexdigest()
        extraction = await current_extraction(session, page_id, text_version.id)
        if extraction and extraction.parent_version_id != text_version.id:
            extraction = None  # Never inherit stale facts from another text version.
        if extraction:
            _, extraction_file, extracted = await results._load(session, extraction.id, document.id)
            extraction_sha = extraction_file.sha256
            from genealogy_matching.adapters import from_artifact

            from_artifact((await results.dto(session, extraction.id)).model_dump(mode="json"))
            mentions = copy.deepcopy(extracted["data"]["mentions"])
            facts = copy.deepcopy(extracted["data"]["facts"])
            originals = {m["id"]: m["name"].get("original") or m["original_text"] for m in mentions}
            mids, fids = {m["id"]: m for m in mentions}, {f["id"]: f for f in facts}
            rows = list(
                await session.scalars(
                    select(ArtifactVersion)
                    .where(
                        ArtifactVersion.page_id == page_id,
                        ArtifactVersion.artifact_kind == "structured_correction",
                        ArtifactVersion.parent_version_id == extraction.id,
                    )
                    .order_by(ArtifactVersion.created_at, ArtifactVersion.id)
                    .limit(MAX_CORRECTIONS + 1)
                )
            )
            if len(rows) > MAX_CORRECTIONS:
                raise ValueError("Structured correction bound exceeded")
            for row in rows:
                _, file, saved = await results._load(session, row.id, document.id)
                data = saved["data"]
                request = data["request"]
                if saved["input_version_id"] != extraction.id or saved["page_id"] != page_id:
                    raise ValueError("Correction provenance differs")
                if request["operation"] == "mention_name":
                    mids[request["target_id"]]["name"] = request["value"]
                elif request["operation"] == "fact_value":
                    target = fids[request["target_id"]]
                    target["value"] = request["value"]
                    target["revision"] += 1
                elif request["operation"] == "add_fact":
                    fact = copy.deepcopy(data["new_fact"])
                    if fact["id"] in fids:
                        raise ValueError("Duplicate corrected fact")
                    facts.append(fact)
                    fids[fact["id"]] = fact
                else:
                    raise ValueError("Unknown structured correction")
                corrections.append((row.id, file.sha256))
            prepared = mention_rows(mentions, facts)
            for item in prepared:
                item["original_name"] = originals[item["mention_id"]]
        else:
            prepared = []
    else:
        prepared = []
    text_chunks = list(chunks(text_value)) if text_value else []
    if len(json.dumps(metadata, ensure_ascii=False).encode()) > 1_000_000:
        raise ValueError("Source metadata bound exceeded")
    fingerprint = digest(
        [
            INDEX_VERSION,
            metadata,
            text_version.id if text_version else None,
            input_sha,
            extraction.id if extraction else None,
            extraction_sha,
            corrections,
            prepared,
        ]
    )
    row = await session.get(SearchPageIndex, page_id, populate_existing=True)
    changed = row is None or row.fingerprint != fingerprint
    if row is None:
        row = SearchPageIndex(page_id=page_id, document_id=document.id)
        session.add(row)
    row.source_id = document.source_id
    row.text_id = text_version.id if text_version else None
    row.extraction_id = extraction.id if extraction else None
    row.correction_ids = [pair[0] for pair in corrections]
    row.fingerprint = fingerprint
    row.source_metadata = metadata
    row.current = text_value is not None
    row.state = "current" if row.current else "no_text"
    row.error_code = None
    row.indexed_at = func.current_timestamp()
    await session.flush()
    if changed:
        # Delete ONLY this component's projection, never C-01 or original artifacts.
        await session.execute(delete(SearchTextChunk).where(SearchTextChunk.page_id == page_id))
        await session.execute(
            delete(SearchMentionIndex).where(SearchMentionIndex.page_id == page_id)
        )
        for chunk in text_chunks:
            session.add(
                SearchTextChunk(
                    page_id=page_id,
                    ordinal=chunk.ordinal,
                    start=chunk.start,
                    finish=chunk.finish,
                    original_text=chunk.text,
                    normalized_text=chunk.normalized,
                    search_vector=vector(session, chunk.normalized),
                )
            )
        for mention in prepared:
            session.add(
                SearchMentionIndex(
                    page_id=page_id,
                    **mention,
                    search_vector=vector(session, mention["normalized_name"]),
                )
            )
        await session.flush()
    return changed


async def refresh_safely(session, page_id, results):
    """Projection failures must not destroy a successfully published immutable result."""
    try:
        async with session.begin_nested():
            changed = await refresh_page(session, page_id, results)
        return "changed" if changed else "unchanged"
    except Exception:
        page = await session.get(DocumentPage, page_id)
        if page is None:
            raise
        row = await session.get(SearchPageIndex, page_id, populate_existing=True)
        if row is None:
            row = SearchPageIndex(
                page_id=page_id,
                document_id=page.document_id,
                correction_ids=[],
                fingerprint="",
                source_metadata={},
            )
            session.add(row)
        row.current = False
        row.state = "failed"
        row.error_code = "INDEX_FAILED"
        await session.flush()
        return "failed"


@dataclass(frozen=True)
class BackfillProgress:
    run_id: str
    cursor: str
    completed: bool
    scanned: int
    changed: int
    failed: int


class SearchIndexService:
    def __init__(self, database, results):
        self.database, self.results = database, results

    async def backfill(self, *, run_id=None, limit=50):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Backfill limit must be 1..100")
        if run_id is None:
            async with self.database.transaction() as session:
                watermark = await session.scalar(select(func.max(DocumentPage.id))) or ""
                run = SearchBackfill(
                    cursor="",
                    high_watermark=watermark,
                    completed=False,
                    scanned=0,
                    changed=0,
                    failed=0,
                )
                session.add(run)
                await session.flush()
                run_id = run.id
        for _ in range(limit):
            # Cursor and a page projection commit atomically; crash resumes at the last commit.
            async with self.database.transaction() as session:
                run = await session.scalar(
                    select(SearchBackfill).where(SearchBackfill.id == run_id).with_for_update()
                )
                if run is None:
                    raise KeyError(run_id)
                if run.completed:
                    break
                page_id = await session.scalar(
                    select(DocumentPage.id)
                    .where(DocumentPage.id > run.cursor, DocumentPage.id <= run.high_watermark)
                    .order_by(DocumentPage.id)
                    .limit(1)
                )
                if page_id is None:
                    run.completed = True
                    break
                outcome = await refresh_safely(session, page_id, self.results)
                run.cursor = page_id
                run.scanned += 1
                run.changed += int(outcome == "changed")
                run.failed += int(outcome == "failed")
        async with self.database.transaction() as session:
            run = await session.get(SearchBackfill, run_id)
            return BackfillProgress(
                run.id, run.cursor, run.completed, run.scanned, run.changed, run.failed
            )

    async def repair(self, *, limit=50, after_page_id=""):
        """Bounded keyset repair of stale/failed rows, without rescanning the archive."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Repair limit must be 1..100")
        if after_page_id:
            from genealogy_matching.models import Identifier
            from pydantic import TypeAdapter

            TypeAdapter(Identifier).validate_python(after_page_id)
        async with self.database.transaction() as session:
            pages = list(
                await session.scalars(
                    select(SearchPageIndex.page_id)
                    .where(
                        SearchPageIndex.state.in_(("stale", "failed")),
                        SearchPageIndex.page_id > after_page_id,
                    )
                    .order_by(SearchPageIndex.page_id)
                    .limit(limit)
                )
            )
        changed = failed = 0
        for page_id in pages:
            async with self.database.transaction() as session:
                outcome = await refresh_safely(session, page_id, self.results)
                changed += int(outcome == "changed")
                failed += int(outcome == "failed")
        return {
            "next_cursor": pages[-1] if pages else after_page_id,
            "processed": len(pages),
            "changed": changed,
            "failed": failed,
        }
