"""C-03.5 read-only PostgreSQL adapter over existing C-03 and C-02 storage."""

import asyncio
import hashlib

from .combined import (
    CombinedConfig,
    CombinedQuery,
    Deadline,
    ReadRelationship,
    SearchBudgetExceeded,
    candidate_mention_ids,
    paginate,
    rank_pages,
)
from .fulltext import IndexEvidenceError
from .models import SearchQuery
from .person_names import prepare_names
from .person_postgres import backend_person_search, names_candidate_sql
from .postgres import candidate_sql


def combined_candidate_sql(query, config):
    """Use a required indexed anchor; otherwise bounded page-PK traversal.

    Preferred features must never remove contradictory or missing candidates.
    Dates/place/kinship-only queries analyze a disclosed bounded page pool; no
    unrestricted JSON/relationship/OCR join is used as a fallback.
    """
    if query.name and query.name.requirement == "required":
        nq = query.name.query().model_copy(update={"include_stale": query.include_stale})
        sql, parameters = names_candidate_sql(
            prepare_names(nq, config.names), budget=config.candidate_budget
        )
    elif query.text and query.text.requirement == "required":
        tq = SearchQuery(
            text=query.text.text, mode=query.text.matching_mode, include_stale=query.include_stale
        )
        # prepare_text carries the include_stale state for proper candidate conditions.
        from .fulltext import prepare_text

        sql, parameters = candidate_sql(prepare_text(tq), budget=config.candidate_budget)
        sql = sql.replace(
            "p.text_id, p.source_metadata",
            "p.text_id, p.extraction_id, p.correction_ids, p.source_metadata",
        )
    else:
        state = (
            "p.state IN ('current','stale')"
            if query.include_stale
            else "p.current AND p.state='current'"
        )
        sql = (
            "SELECT p.page_id,p.document_id,p.source_id,p.text_id,p.extraction_id,p.correction_ids,p.source_metadata,p.current,p.state "
            f"FROM search_pages p WHERE p.text_id IS NOT NULL AND p.source_id IS NOT NULL AND {state} ORDER BY p.page_id LIMIT :take"
        )
        parameters = {"take": config.candidate_budget + 1}
    # Apply only mandatory source constraints before the candidate bound.
    conditions = []
    if (
        query.name
        and query.name.requirement == "required"
        and query.text
        and query.text.requirement == "required"
    ):
        for i, term in enumerate(dict.fromkeys(query.text.prepared().terms)):
            key = f"combined_term_{i}"
            parameters[key] = term
            conditions.append(
                f"EXISTS (SELECT 1 FROM search_text_chunks c WHERE c.page_id=p.page_id AND c.search_vector @@ plainto_tsquery('simple', :{key}))"
            )
    for i, c in enumerate(query.sources):
        if c.requirement != "required":
            continue
        key = f"source_value_{i}"
        parameters[key] = c.value
        if c.field in {"document_id", "source_id"}:
            conditions.append(f"p.{c.field} = :{key}")
        elif c.field == "document_type":
            conditions.append(f"p.source_metadata ->> 'document_type' = :{key}")
        # Archive normalization is verified with C-01 in the bounded pool.
    if conditions:
        # The outer order is the last ORDER BY (anchors may contain subqueries).
        position = sql.rindex(" ORDER BY ")
        sql = sql[:position] + " AND " + " AND ".join(conditions) + sql[position:]
    return sql, parameters


class PostgresCombinedSearch:
    def __init__(self, database, load_page, *, load_relationships=None, config=None):
        self.database, self.load_page, self.load_relationships = (
            database,
            load_page,
            load_relationships,
        )
        self.config = CombinedConfig.model_validate((config or CombinedConfig()).model_dump())

    async def search(self, query, *, cursor=None):
        query = CombinedQuery.model_validate(query.model_dump())
        deadline = Deadline(self.config)
        try:
            async with asyncio.timeout(self.config.time_budget_seconds):
                return await self._search(query, cursor, deadline)
        except TimeoutError as exc:
            raise SearchBudgetExceeded(
                "Истёк бюджет времени; частичный анализ не возвращён"
            ) from exc

    async def _search(self, query, cursor, deadline):
        from sqlalchemy import text

        sql, parameters = combined_candidate_sql(query, self.config)
        async with self.database.transaction() as session:
            if session.bind.dialect.name != "postgresql":
                raise NotImplementedError(
                    "Combined search requires existing PostgreSQL C-03 indexes"
                )
            await session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            timeout = min(
                self.config.statement_timeout_ms,
                max(1, int(self.config.time_budget_seconds * 1000)),
            )
            await session.execute(
                text("SELECT set_config('statement_timeout', :timeout, true)"),
                {"timeout": str(timeout)},
            )
            snapshot = hashlib.sha256(
                (await session.scalar(text("SELECT pg_current_snapshot()::text"))).encode()
            ).hexdigest()
            rows = (await session.execute(text(sql), parameters)).mappings().all()
            pages = []
            for row in rows[: self.config.candidate_budget]:
                deadline.check()
                page = await self.load_page(session, row)
                v = page.text_version
                if (v.id, v.document_id, v.page_id, v.source_id, v.sha256) != (
                    row["text_id"],
                    row["document_id"],
                    row["page_id"],
                    row["source_id"],
                    row["source_metadata"].get("text_sha256"),
                ):
                    raise IndexEvidenceError(
                        "Indexed source/version/digest differs from saved evidence"
                    )
                if page.current != (row["current"] and row["state"] == "current") or (
                    page.dataset and page.dataset.extraction_version_id != row["extraction_id"]
                ):
                    raise IndexEvidenceError(
                        "Indexed extraction/current state differs from saved evidence"
                    )
                # Enforce aggregate input budget during IO, before retaining more pages.
                deadline.consume(page.model_dump(mode="json"))
                pages.append(page)
            edges = ()
            if query.relatives:
                mids = candidate_mention_ids(pages, query, self.config, deadline)
                if mids and self.load_relationships is None:
                    raise NotImplementedError("Relative criteria require a C-02 batch reader")
                edges = (
                    await self.load_relationships(session, mids, self.config, deadline)
                    if mids
                    else ()
                )
            # IO already consumed pages; avoid charging them twice, retain the SAME deadline.
            charged = deadline.input_bytes
            deadline.input_bytes = 0
            hits, examined, analyzed, reasons, pool = rank_pages(
                pages,
                query,
                self.config,
                relationships=edges,
                deadline=deadline,
                candidate_truncated=len(rows) > self.config.candidate_budget,
            )
            deadline.input_bytes = max(charged, deadline.input_bytes)
            if any(row["correction_ids"] for row in rows[: self.config.candidate_budget]):
                reasons = (
                    *reasons,
                    "На части страниц есть structured corrections: извлечённые факты отложены до перерасчёта; доступен исходный OCR",
                )
            result = paginate(
                hits,
                query,
                self.config,
                pool=pool,
                examined=examined,
                analyzed=analyzed,
                reasons=reasons,
                cursor=cursor,
                snapshot=snapshot,
            )
            deadline.check()
            return result


async def read_backend_relationships(session, mids, config, deadline, service):
    """Constant-number batch queries, scoped to candidate endpoints and bounded edges.

    Respect the EXACT decision revision (not latest) for confirmed relationships.
    current_many is C-02's existing read-only freshness check; no sync/infer call.
    """
    from genealogy_api.models import RelationRun
    from genealogy_matching.relationships.models import ProvenanceRef
    from sqlalchemy import select, text

    if not mids:
        return ()
    if len(mids) > config.hit_budget:
        raise SearchBudgetExceeded("Пул endpoints C-02 превышает бюджет кандидатов")
    scope = sorted(mids)
    sql = """
    WITH bounded AS MATERIALIZED (
      SELECT * FROM relation_proposals
      WHERE subject_id = ANY(:mids) OR object_id = ANY(:mids)
      ORDER BY id LIMIT :take
    )
    SELECT p.id,p.subject_id,p.object_id,p.status,d.id AS decision_id,d.action,
           r.id AS revision_id,r.run_id,r.result
    FROM bounded p
    LEFT JOIN relation_decisions d ON d.proposal_id=p.id AND d.decision_version=p.decision_version
    LEFT JOIN LATERAL (
      SELECT r.* FROM relation_revisions r WHERE r.proposal_id=p.id
      AND (p.status <> 'confirmed' OR r.id=d.revision_id)
      ORDER BY r.revision DESC LIMIT 1
    ) r ON true
    ORDER BY p.id
    """
    rows = (
        (await session.execute(text(sql), {"mids": scope, "take": config.relationship_budget + 1}))
        .mappings()
        .all()
    )
    if len(rows) > config.relationship_budget:
        raise SearchBudgetExceeded("Исчерпан бюджет отношений C-02; сузьте пул")
    deadline.consume([dict(row) for row in rows])
    if any(row["result"] is None for row in rows):
        raise IndexEvidenceError("C-02 relationship lacks the required revision/decision")
    run_ids = {row["run_id"] for row in rows}
    runs = {
        r.id: r
        for r in await session.scalars(select(RelationRun).where(RelationRun.id.in_(run_ids)))
    }
    deadline.consume([r.manifest for r in runs.values()])
    # Restrict C-02 freshness dependency fanout before calling its batch reader.
    if (
        len({p for r in runs.values() for p in r.manifest["pages"]}) > 100
        or len({m for r in runs.values() for m in r.manifest["mention_ids"]}) > 2000
    ):
        raise SearchBudgetExceeded("Зависимости C-02 превышают бюджет свежести")
    if (
        len({p for r in runs.values() for p in r.manifest["confirmed_decisions"]})
        > config.relationship_budget
    ):
        raise SearchBudgetExceeded("Зависимости решений C-02 превышают бюджет")
    documents = sorted({r.document_id for r in runs.values() if r.document_id})
    doc_pages = (
        await session.execute(
            text("SELECT id FROM document_pages WHERE document_id=ANY(:documents) LIMIT :take"),
            {"documents": documents, "take": config.relationship_budget + 1},
        )
    ).all()
    if len(doc_pages) > config.relationship_budget:
        raise SearchBudgetExceeded("Страницы документов C-02 превышают бюджет свежести")
    pages = sorted({p for r in runs.values() for p in r.manifest["pages"]})
    all_mids = sorted({m for r in runs.values() for m in r.manifest["mention_ids"]})
    for bounded_sql, params in (
        (
            "SELECT id FROM artifact_versions WHERE page_id = ANY(:scope) AND artifact_kind='structured_correction' LIMIT :take",
            {"scope": pages},
        ),
        (
            "SELECT d.id FROM match_decisions d JOIN match_proposals p ON p.id=d.proposal_id WHERE p.left_mention_id = ANY(:scope) OR p.right_mention_id = ANY(:scope) LIMIT :take",
            {"scope": all_mids},
        ),
    ):
        counted = (
            await session.execute(
                text(bounded_sql), {**params, "take": config.relationship_budget + 1}
            )
        ).all()
        if len(counted) > config.relationship_budget:
            raise SearchBudgetExceeded("Свидетельства свежести C-02 превышают бюджет отношений")
    freshness = await service.current_many(session, runs)
    result = []
    for row in rows:
        deadline.check()
        if row["status"] == "confirmed" and row["action"] != "confirm":
            raise IndexEvidenceError("Confirmed C-02 relationship lacks a confirming decision")
        data = row["result"]
        # API hydrates source refs with navigation links; the existing C-owned model
        # intentionally accepts only its provenance fields.
        refs = tuple(
            ProvenanceRef.model_validate(
                {k: v for k, v in ref.items() if k in ProvenanceRef.model_fields}
            )
            for ref in data["source_refs"]
        )
        result.append(
            ReadRelationship(
                id=row["id"],
                subject_id=row["subject_id"],
                object_id=row["object_id"],
                relationship=data["relationship"],
                status=row["status"],
                current=freshness[row["run_id"]],
                source_refs=refs,
                revision_id=row["revision_id"],
                decision_id=row["decision_id"],
            )
        )
    return tuple(result)


def backend_combined_search(results, *, config=None):
    """Library factory over authenticated ResultService; no route, registry or writes."""
    from genealogy_api.services.relationships import RelationshipService

    person = backend_person_search(results)
    relations = RelationshipService(results.database, results.settings)

    async def load_relationships(session, mids, settings, deadline):
        return await read_backend_relationships(session, mids, settings, deadline, relations)

    return PostgresCombinedSearch(
        results.database, person.load_page, load_relationships=load_relationships, config=config
    )
