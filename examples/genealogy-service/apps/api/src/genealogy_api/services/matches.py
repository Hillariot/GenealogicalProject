"""C-01 PostgreSQL/SQLite integration. Explicit bounded search, immutable evidence, no merging."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from genealogy_extraction.qwen import (
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenUnavailable,
    qwen_client,
)
from genealogy_extraction.qwen_matching import assess_pair
from genealogy_matching import CollectionCandidateSource
from genealogy_matching.adapters import from_artifact
from genealogy_matching.candidates import name_search_relevance
from genealogy_matching.models import (
    Fact,
    Mention,
    MentionFacts,
    NameVariant,
    SourceRef,
    UncertainValue,
)
from genealogy_matching.preparation import PreparedRecord, prepare_records
from genealogy_matching.ranking import compare_records
from sqlalchemy import and_, case, exists, func, or_, select
from starlette.concurrency import run_in_threadpool

from genealogy_api.matching_models import (
    MatchDecision,
    MatchingKey,
    MatchingMention,
    MatchingPage,
    MatchingRecord,
    MatchProposal,
    MatchRevision,
)
from genealogy_api.models import (
    ArchiveReference,
    ArtifactVersion,
    Document,
    DocumentPage,
    StoredFile,
    User,
)
from genealogy_api.schemas.matches import MatchSearch
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.results import (
    ResultService,
    current_extraction,
    current_text_version,
    stable_id,
)

MAX_CANDIDATES = 200


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def compact_record(record):
    """Avoid copying entire OCR pages into every searchable occurrence."""
    payload = record.model_dump(mode="json")
    for version in payload["inputs"]:
        version.pop("text", None)
    if payload["source_snapshot"]:
        payload["source_snapshot"].pop("original_text", None)
    return payload


def assessment_input(prepared):
    mention = prepared.record.mention
    evidence = {
        mention.id: {
            "predicate": "name",
            "value": mention.name.model_dump(mode="json"),
            "source_refs": [ref.model_dump(mode="json") for ref in mention.source_refs],
        }
    }
    for fact in prepared.record.facts:
        evidence[fact.id] = {
            "predicate": fact.predicate,
            "value": fact.value.model_dump(mode="json"),
            "source_refs": [ref.model_dump(mode="json") for ref in fact.source_refs],
        }
    return {
        "mention_id": mention.id,
        "name_variants": [variant.original for variant in mention.alternative_names],
        "archive": (prepared.source_snapshot or {}).get("archive_description"),
        "evidence": evidence,
    }


def blocking_keys(record):
    source = CollectionCandidateSource(())
    keys = source.blocking_keys(record)
    if record.name.key:
        keys.add(("full", record.name.key))
    for variant in record.record.mention.alternative_names:
        from genealogy_matching.names import normalize_text

        keys.add(("full", normalize_text(variant.original).key))
    return keys


async def signatures(session, page_ids, snapshot=None):
    if not page_ids:
        return {}
    rows = (
        await session.execute(
            select(DocumentPage, Document, ArchiveReference, StoredFile)
            .join(Document, Document.id == DocumentPage.document_id)
            .outerjoin(ArchiveReference, ArchiveReference.document_id == Document.id)
            .join(StoredFile, StoredFile.id == DocumentPage.original_file_id)
            .where(DocumentPage.id.in_(page_ids))
        )
    ).all()
    return {
        page.id: digest(
            [
                doc.id,
                snapshot["id"] if snapshot else doc.source_id,
                snapshot["title"] if snapshot else doc.title,
                doc.kind,
                doc.description,
                page.page_number,
                page.archive_sheet,
                page.scan_number,
                file.id,
                file.sha256,
                [
                    snapshot["archive_description"].get(k)
                    if snapshot
                    else getattr(archive, k, None)
                    for k in ("repository", "fond", "inventory", "file", "sheets", "description")
                ],
            ]
        )
        for page, doc, archive, file in rows
    }


async def lock_pages(session, page_ids):
    # Same lock order for publication, backfill, search and decisions.
    return list(
        await session.scalars(
            select(DocumentPage)
            .where(DocumentPage.id.in_(page_ids))
            .order_by(DocumentPage.id)
            .with_for_update()
        )
    )


async def sync_page(session, page_id, results):
    await lock_pages(session, [page_id])
    state = await session.get(MatchingPage, page_id)
    if state is None:
        state = MatchingPage(page_id=page_id)
        session.add(state)

    text = await current_text_version(session, page_id)
    extraction = await current_extraction(session, page_id, text.id if text else None)
    previous = state.extraction_id
    state.text_id = text.id if text else None
    if extraction is None:
        state.extraction_id = None
        await session.flush()
        return 0
    if previous == extraction.id:
        await session.flush()
        return 0
    artifact = (await results.dto(session, extraction.id)).model_dump(mode="json")
    dataset = from_artifact(artifact)
    signature = (await signatures(session, [page_id], dataset.source_snapshot))[page_id]
    prepared = await run_in_threadpool(prepare_records, dataset)
    existing_ids = set(
        await session.scalars(
            select(MatchingRecord.id).where(MatchingRecord.extraction_id == extraction.id)
        )
    )
    mids = [r.record.mention.id for r in prepared]
    cards = (
        {
            r.id: r
            for r in await session.scalars(
                select(MatchingMention).where(MatchingMention.id.in_(mids))
            )
        }
        if mids
        else {}
    )
    for mid in mids:
        if mid in cards and cards[mid].page_id != page_id:
            raise ServiceError(409, "Mention ID reused on another page")
        if mid not in cards:
            session.add(MatchingMention(id=mid, page_id=page_id))
    await session.flush()
    rows, keys = [], []
    for record in prepared:
        mention = record.record.mention
        rid = stable_id("matching-record", extraction.id, mention.id)
        if rid in existing_ids:
            continue
        rows.append(
            MatchingRecord(
                id=rid,
                mention_id=mention.id,
                document_id=extraction.document_id,
                page_id=page_id,
                extraction_id=extraction.id,
                text_id=extraction.parent_version_id,
                source_signature=signature,
                prepared=compact_record(record),
            )
        )
        keys.extend(
            MatchingKey(record_id=rid, kind=k, value=v) for k, v in sorted(blocking_keys(record))
        )
    session.add_all(rows)
    await session.flush()
    session.add_all(keys)
    added = len(rows)
    state.extraction_id = extraction.id
    await session.flush()
    return added


def query_record(body):
    # These IDs describe only a transient user query, never persisted archive/person IDs.
    ref = SourceRef(source_id="user-query", document_id="user-query", page_id=None, quote=body.name)
    mention = Mention(
        id="user-query",
        name=UncertainValue(value=body.name, original=body.name, precision="exact"),
        original_text=body.name,
        parts=body.parts,
        alternative_names=tuple(
            NameVariant(
                original=v, kind="spelling", basis="User search variant", source_refs=(ref,)
            )
            for v in body.variants
        ),
        source_refs=(ref,),
        input_version_ids=("user-query",),
    )
    facts = tuple(
        Fact(
            id=f"query-fact-{i}",
            subject_id=mention.id,
            predicate=f.predicate,
            value=f.value,
            basis="Unverified user search information",
            source_refs=(ref,),
            depends_on_ids=("user-query",),
        )
        for i, f in enumerate(body.facts)
    )
    from genealogy_matching.names import RussianNameNormalizer

    norm = RussianNameNormalizer()
    return PreparedRecord(
        record=MentionFacts(mention=mention, facts=facts),
        inputs=(),
        spans=(),
        name=norm.normalize(body.name, parts=body.parts),
        surname=norm.normalize(body.parts.surname, component="surname"),
        given_name=norm.normalize(body.parts.given_name, component="given_name"),
        patronymic=norm.normalize(body.parts.patronymic, component="patronymic"),
        dictionary_version=norm.dictionary.version,
        input_status="available",
        extraction_version_id=None,
        artifact_sha256=None,
        source_snapshot=None,
        limitations=("Transient unverified user query; no archive source",),
    )


class MatchingService:
    def __init__(self, database, settings):
        self.database, self.settings = database, settings
        self.results = ResultService(database, settings)

    async def index(self, after_page_id="", limit=50):
        async with self.database.transaction() as session:
            ids = list(
                await session.scalars(
                    select(DocumentPage.id)
                    .where(DocumentPage.id > after_page_id)
                    .order_by(DocumentPage.id)
                    .limit(limit + 1)
                )
            )
            count = 0
            for pid in ids[:limit]:
                count += await sync_page(session, pid, self.results)
            return {
                "pages": len(ids[:limit]),
                "records_added": count,
                "next_after_page_id": ids[limit - 1] if len(ids) > limit else None,
                "complete": len(ids) <= limit,
            }

    async def require_index(self, session):
        # Detect missing/backdated projections without reading any JSON or rebuilding on GET.
        missing = await session.scalar(
            select(DocumentPage.id)
            .where(
                exists(
                    select(ArtifactVersion.id).where(
                        ArtifactVersion.page_id == DocumentPage.id,
                        ArtifactVersion.artifact_kind == "extraction",
                    )
                ),
                ~exists(
                    select(MatchingPage.page_id).where(MatchingPage.page_id == DocumentPage.id)
                ),
            )
            .limit(1)
        )
        if missing:
            raise ServiceError(
                409,
                "Matching index incomplete; POST /api/v1/matches/index through all page cursors",
            )

    async def record(self, session, mention_id):
        row = await session.scalar(
            select(MatchingRecord)
            .join(ArtifactVersion, ArtifactVersion.id == MatchingRecord.extraction_id)
            .join(MatchingPage, MatchingPage.page_id == MatchingRecord.page_id)
            .where(MatchingRecord.mention_id == mention_id)
            .order_by(
                case(
                    (
                        and_(
                            MatchingPage.extraction_id == MatchingRecord.extraction_id,
                            MatchingPage.text_id == MatchingRecord.text_id,
                        ),
                        1,
                    ),
                    else_=0,
                ).desc(),
                ArtifactVersion.created_at.desc(),
                ArtifactVersion.id,
            )
            .limit(1)
        )
        if row is None:
            raise ServiceError(404, "Indexed mention not found")
        return row

    async def freshness(self, session, records):
        pids = {r.page_id for r in records}
        states = (
            {
                p.page_id: p
                for p in await session.scalars(
                    select(MatchingPage).where(MatchingPage.page_id.in_(pids))
                )
            }
            if pids
            else {}
        )
        sigs = await signatures(session, pids)
        # Structured edits are not consumed by the matching algorithm yet.
        # Preserve old evidence, but never advertise its assumptions as current.
        reviewed = (
            set(
                await session.scalars(
                    select(ArtifactVersion.page_id).where(
                        ArtifactVersion.page_id.in_(pids),
                        ArtifactVersion.artifact_kind == "structured_correction",
                    )
                )
            )
            if pids
            else set()
        )
        return {
            r.id: bool(
                (p := states.get(r.page_id))
                and p.extraction_id == r.extraction_id
                and p.text_id == r.text_id
                and sigs.get(r.page_id) == r.source_signature
                and r.page_id not in reviewed
            )
            for r in records
        }

    def card(self, row, current):
        record = row.prepared
        return {
            "record_id": row.id,
            "mention_id": row.mention_id,
            "person_id": record["record"]["mention"]["person_id"],
            "document_id": row.document_id,
            "page_id": row.page_id,
            "image_url": f"/api/v1/documents/{row.document_id}/pages/{row.page_id}/image",
            "extraction_version_id": row.extraction_id,
            "text_version_id": row.text_id,
            "text_url": f"/api/v1/documents/{row.document_id}/results/{row.text_id}",
            "extraction_url": f"/api/v1/documents/{row.document_id}/results/{row.extraction_id}",
            "current": current,
            "record": record,
        }

    async def mentions(self, q="", document_id=None, limit=20, offset=0, **filters):
        from genealogy_api.services.person_catalog import catalogue_query

        async with self.database.transaction() as session:
            query, order = await catalogue_query(session, q, document_id, **filters)
            total = await session.scalar(select(func.count()).select_from(query.subquery()))
            rows = (await session.execute(query.order_by(*order).limit(limit).offset(offset))).all()
            fresh = await self.freshness(session, [row for row, *_ in rows])
            return {
                "items": [
                    {
                        **self.card(row, fresh[row.id]),
                        "catalogue": {
                            "surname": surname,
                            "group": group,
                            "has_confirmed_relations": confirmed,
                        },
                    }
                    for row, surname, confirmed, group in rows
                ],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    async def mention(self, mention_id):
        async with self.database.transaction() as session:
            row = await self.record(session, mention_id)
            fresh = await self.freshness(session, [row])
            return self.card(row, fresh[row.id])

    async def candidates(self, session, query, body):
        keys = sorted(blocking_keys(query))
        if not keys:
            raise ServiceError(422, "Search requires informative name or facts")
        if len(keys) > 400:
            raise ServiceError(422, "Search exceeds blocking-key budget (400)")
        weight = case((MatchingKey.kind == "full", 1000), (MatchingKey.kind == "gram", 1), else_=4)
        votes = func.sum(weight)
        sql = (
            select(MatchingKey.record_id)
            .join(MatchingRecord, MatchingRecord.id == MatchingKey.record_id)
            .join(MatchingPage, MatchingPage.page_id == MatchingRecord.page_id)
            .where(
                or_(*(and_(MatchingKey.kind == k, MatchingKey.value == v) for k, v in keys)),
                MatchingPage.extraction_id == MatchingRecord.extraction_id,
                MatchingPage.text_id == MatchingRecord.text_id,
                MatchingRecord.mention_id != query.record.mention.id,
            )
        )
        if body.document_id:
            sql = sql.where(MatchingRecord.document_id == body.document_id)
        if body.source_id:
            sql = sql.join(Document, Document.id == MatchingRecord.document_id).where(
                Document.source_id == body.source_id
            )
        ids = list(
            await session.scalars(
                sql.group_by(MatchingKey.record_id)
                .order_by(votes.desc(), MatchingKey.record_id)
                .limit(MAX_CANDIDATES + 1)
            )
        )
        rows = (
            list(
                await session.scalars(
                    select(MatchingRecord).where(MatchingRecord.id.in_(ids[:MAX_CANDIDATES]))
                )
            )
            if ids
            else []
        )
        return rows, len(ids) > MAX_CANDIDATES

    async def search(self, body):
        query = query_record(body)
        async with self.database.transaction() as session:
            await self.require_index(session)
            rows, truncated = await self.candidates(session, query, body)
            fresh = await self.freshness(session, rows)
            rows = [r for r in rows if fresh[r.id]]

            def rank():
                matches = []
                for row in rows:
                    candidate = PreparedRecord.model_validate(row.prepared)
                    relevance = name_search_relevance(query, candidate)
                    if relevance is None:
                        continue
                    match = compare_records(query, candidate)
                    match = match.model_copy(
                        update={
                            "explanations": (relevance, *match.explanations),
                        }
                    )
                    matches.append((row, match))
                return sorted(
                    [(r, m) for r, m in matches if m.score >= body.min_score],
                    key=lambda pair: (-pair[1].score, pair[0].mention_id),
                )

            ranked = await run_in_threadpool(rank)
            return {
                "items": [
                    {
                        "candidate": self.card(r, True),
                        "comparison": m.model_dump(mode="json"),
                        "match_id": None,
                        "matches_url": f"/api/v1/mentions/{r.mention_id}/matches",
                    }
                    for r, m in ranked[body.offset : body.offset + body.limit]
                ],
                "total": len(ranked),
                "limit": body.limit,
                "offset": body.offset,
                "checked_candidates": len(rows),
                "truncated": truncated,
                "scope": "all indexed current extracted documents; total within bounded candidate pool",
                "query_is_archive_record": False,
            }

    async def refresh(self, mention_id, min_score=0):
        async with self.database.transaction() as session:
            await self.require_index(session)
            source = await self.record(session, mention_id)
            query = PreparedRecord.model_validate(source.prepared)
            rows, truncated = await self.candidates(
                session, query, MatchSearch(name=query.name.original or "query")
            )
            await lock_pages(session, sorted({source.page_id, *(r.page_id for r in rows)}))
            fresh = await self.freshness(session, [source, *rows])
            if not fresh[source.id]:
                raise ServiceError(409, "Source mention is stale; re-extract selected current text")
            rows = [r for r in rows if fresh[r.id]]

            def rank():
                return [
                    (r, compare_records(query, PreparedRecord.model_validate(r.prepared)))
                    for r in rows
                ]

            ranked = await run_in_threadpool(rank)
            ids = []
            for candidate, comparison in sorted(ranked, key=lambda p: p[0].mention_id):
                if comparison.score < min_score:
                    continue
                left, right = sorted([source, candidate], key=lambda r: r.mention_id)
                pid = stable_id("match", left.mention_id, right.mention_id)
                proposal = await session.get(MatchProposal, pid, with_for_update=True)
                if proposal is None:
                    proposal = MatchProposal(
                        id=pid, left_mention_id=left.mention_id, right_mention_id=right.mention_id
                    )
                    session.add(proposal)
                    await session.flush()
                # Canonical comparison makes A→B / B→A byte-identical.
                result = (
                    comparison
                    if left is source
                    else await run_in_threadpool(
                        compare_records,
                        PreparedRecord.model_validate(left.prepared),
                        PreparedRecord.model_validate(right.prepared),
                    )
                )
                data = result.model_dump(mode="json")
                fingerprint = digest([left.id, right.id, data])
                old = await session.scalar(
                    select(MatchRevision).where(
                        MatchRevision.proposal_id == pid, MatchRevision.fingerprint == fingerprint
                    )
                )
                if old is None:
                    number = (
                        await session.scalar(
                            select(func.max(MatchRevision.revision)).where(
                                MatchRevision.proposal_id == pid
                            )
                        )
                        or 0
                    ) + 1
                    session.add(
                        MatchRevision(
                            id=stable_id("match-revision", pid, fingerprint),
                            proposal_id=pid,
                            revision=number,
                            fingerprint=fingerprint,
                            left_record_id=left.id,
                            right_record_id=right.id,
                            score=result.score,
                            result=data,
                        )
                    )
                    await session.flush()
                ids.append(pid)
            # Recheck under held page locks before commit: late workers cannot publish current results.
            final = await self.freshness(session, [source, *rows])
            if not all(final.values()):
                raise ServiceError(409, "Inputs changed during matching; retry explicitly")
            return {
                "match_ids": ids,
                "checked_candidates": len(rows),
                "truncated": truncated,
                "merge_performed": False,
            }

    async def assess(self, mention_id, limit, min_score):
        if not self.settings.nlp_matching_enabled:
            raise ServiceError(503, "Qwen matching is disabled")
        async with self.database.transaction() as session:
            await self.require_index(session)
            source = await self.record(session, mention_id)
            query = PreparedRecord.model_validate(source.prepared)
            rows, truncated = await self.candidates(
                session, query, MatchSearch(name=query.name.original or "query")
            )
            fresh = await self.freshness(session, [source, *rows])
            if not fresh[source.id]:
                raise ServiceError(409, "Source mention is stale; re-extract selected current text")
            rows = [row for row in rows if fresh[row.id]]

        def judge():
            ranked = []
            for row in rows:
                prepared = PreparedRecord.model_validate(row.prepared)
                score = compare_records(query, prepared).score
                if score >= min_score:
                    ranked.append((score, row, prepared))
            ranked.sort(key=lambda item: (-item[0], item[1].mention_id))
            left = assessment_input(query)
            client = qwen_client(self.settings.qwen)
            assessed = []
            for score, row, prepared in ranked[:limit]:
                result = assess_pair(client, left, assessment_input(prepared))
                assessed.append(
                    (row, {"candidate": self.card(row, True), "score": score, **result})
                )
            return assessed, len(ranked) > limit

        try:
            assessed, ranked_truncated = await run_in_threadpool(judge)
        except (QwenUnavailable, TimeoutError, ConnectionError):
            raise ServiceError(
                503, "Qwen server is not configured or temporarily unavailable"
            ) from None
        except QwenContextExceeded:
            raise ServiceError(422, "Candidate pair exceeds Qwen's context budget") from None
        except QwenInvalidOutput:
            raise ServiceError(502, "Qwen returned invalid matching evidence") from None
        async with self.database.transaction() as session:
            if not all(
                (await self.freshness(session, [source, *(row for row, _ in assessed)])).values()
            ):
                raise ServiceError(409, "Inputs changed during Qwen matching; retry explicitly")
        return {
            "source": self.card(source, True),
            "items": [item for _, item in assessed],
            "model": self.settings.qwen.model,
            "checked_candidates": len(rows),
            "truncated": truncated or ranked_truncated,
            "merge_performed": False,
        }

    async def latest(self, session, proposal_id):
        return await session.scalar(
            select(MatchRevision)
            .where(MatchRevision.proposal_id == proposal_id)
            .order_by(MatchRevision.revision.desc())
            .limit(1)
        )

    async def detail(self, proposal_id, history_limit=50, history_offset=0):
        async with self.database.transaction() as session:
            proposal = await session.get(MatchProposal, proposal_id)
            if proposal is None:
                raise ServiceError(404, "Match not found")
            revision = await self.latest(session, proposal_id)
            rows = {
                r.id: r
                for r in await session.scalars(
                    select(MatchingRecord).where(
                        MatchingRecord.id.in_([revision.left_record_id, revision.right_record_id])
                    )
                )
            }
            fresh = await self.freshness(session, list(rows.values()))
            decisions = list(
                await session.scalars(
                    select(MatchDecision)
                    .where(MatchDecision.proposal_id == proposal_id)
                    .order_by(MatchDecision.created_at, MatchDecision.id)
                    .limit(history_limit)
                    .offset(history_offset)
                )
            )
            history_total = await session.scalar(
                select(func.count())
                .select_from(MatchDecision)
                .where(MatchDecision.proposal_id == proposal_id)
            )
            return {
                "id": proposal.id,
                "status": proposal.status,
                "current": all(fresh.values()),
                "revision_id": revision.id,
                "revision": revision.revision,
                "comparison": revision.result,
                "left": self.card(rows[revision.left_record_id], fresh[revision.left_record_id]),
                "right": self.card(rows[revision.right_record_id], fresh[revision.right_record_id]),
                "decisions": [
                    {
                        "id": d.id,
                        "reviewer_id": d.reviewer_id,
                        "created_at": d.created_at,
                        "revision_id": d.revision_id,
                        "previous_status": d.previous_status,
                        "action": d.action,
                        "reason": d.reason,
                    }
                    for d in decisions
                ],
                "history_total": history_total,
                "history_limit": history_limit,
                "history_offset": history_offset,
                "revisions_url": f"/api/v1/matches/{proposal.id}/revisions",
                "merge_performed": False,
            }

    async def list_matches(self, mention_id, limit=20, offset=0):
        async with self.database.transaction() as session:
            await self.record(session, mention_id)
            latest = (
                select(MatchRevision.proposal_id, func.max(MatchRevision.revision).label("number"))
                .group_by(MatchRevision.proposal_id)
                .subquery()
            )
            sql = (
                select(MatchProposal, MatchRevision)
                .join(latest, latest.c.proposal_id == MatchProposal.id)
                .join(
                    MatchRevision,
                    (MatchRevision.proposal_id == latest.c.proposal_id)
                    & (MatchRevision.revision == latest.c.number),
                )
                .where(
                    or_(
                        MatchProposal.left_mention_id == mention_id,
                        MatchProposal.right_mention_id == mention_id,
                    )
                )
            )
            total = await session.scalar(select(func.count()).select_from(sql.subquery()))
            pairs = (
                await session.execute(
                    sql.order_by(MatchRevision.score.desc(), MatchProposal.id)
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
            rids = {rid for _, v in pairs for rid in [v.left_record_id, v.right_record_id]}
            records = (
                {
                    r.id: r
                    for r in await session.scalars(
                        select(MatchingRecord).where(MatchingRecord.id.in_(rids))
                    )
                }
                if rids
                else {}
            )
            fresh = await self.freshness(session, list(records.values()))
            return {
                "items": [
                    {
                        "id": p.id,
                        "status": p.status,
                        "revision_id": v.id,
                        "current": fresh[v.left_record_id] and fresh[v.right_record_id],
                        "comparison": v.result,
                        "candidate": self.card(
                            records[
                                v.right_record_id
                                if p.left_mention_id == mention_id
                                else v.left_record_id
                            ],
                            fresh[
                                v.right_record_id
                                if p.left_mention_id == mention_id
                                else v.left_record_id
                            ],
                        ),
                    }
                    for p, v in pairs
                ],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    async def revisions(self, proposal_id, limit=20, offset=0):
        async with self.database.transaction() as session:
            if await session.get(MatchProposal, proposal_id) is None:
                raise ServiceError(404, "Match not found")
            rows = list(
                await session.scalars(
                    select(MatchRevision)
                    .where(MatchRevision.proposal_id == proposal_id)
                    .order_by(MatchRevision.revision)
                    .limit(limit)
                    .offset(offset)
                )
            )
            return {
                "items": [
                    {
                        "id": r.id,
                        "revision": r.revision,
                        "created_at": r.created_at,
                        "left_record_id": r.left_record_id,
                        "right_record_id": r.right_record_id,
                        "comparison": r.result,
                    }
                    for r in rows
                ],
                "limit": limit,
                "offset": offset,
            }

    async def decide(self, proposal_id, body, principal):
        async with self.database.transaction() as session:
            proposal = await session.get(MatchProposal, proposal_id)
            if proposal is None:
                raise ServiceError(404, "Match not found")
            revision = await self.latest(session, proposal_id)
            rows = list(
                await session.scalars(
                    select(MatchingRecord).where(
                        MatchingRecord.id.in_([revision.left_record_id, revision.right_record_id])
                    )
                )
            )
            await lock_pages(session, sorted({r.page_id for r in rows}))
            await session.refresh(proposal, with_for_update=True)
            current_revision = await self.latest(session, proposal_id)
            if current_revision.id != body.revision_id or current_revision.id != revision.id:
                raise ServiceError(409, "Proposal revision changed; review the latest revision")
            if not all((await self.freshness(session, rows)).values()):
                raise ServiceError(409, "Proposal is stale; re-extract and refresh explicitly")
            user = await session.get(User, principal.id, with_for_update=True)
            if user is None or not user.is_active or user.role != "researcher":
                raise ServiceError(403, "Active researcher required")
            session.add(
                MatchDecision(
                    id="id_" + uuid4().hex,
                    proposal_id=proposal.id,
                    revision_id=revision.id,
                    reviewer_id=user.id,
                    action=body.action,
                    previous_status=proposal.status,
                    reason=body.reason,
                    created_at=datetime.now(UTC),
                )
            )
            proposal.status = "confirmed" if body.action == "confirm" else "rejected"
            await session.flush()
            return {
                "id": proposal.id,
                "status": proposal.status,
                "revision_id": revision.id,
                "reviewer_id": user.id,
                "merge_performed": False,
            }
