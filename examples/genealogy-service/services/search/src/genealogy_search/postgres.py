"""Optional PostgreSQL C-03.2 adapter. Uses the caller's transaction lifecycle."""

import hashlib
from collections.abc import Awaitable, Callable
from typing import Any

from .fulltext import (
    FullTextResult,
    PreparedText,
    StaleSearchCursor,
    StoredText,
    decode_cursor,
    encode_cursor,
    make_hit,
    prepare_text,
)
from .models import SearchQuery


def candidate_sql(prepared: PreparedText, *, after=None, budget=100):
    """Bound values only. Separate indexed semijoins allow words on different chunks.

    PostgreSQL may choose a sequential scan for small/nonselective corpora; there
    are no enable_seqscan switches or unindexed whole-corpus substring predicates.
    """
    conditions = ["p.text_id IS NOT NULL", "p.source_id IS NOT NULL"]
    conditions += (
        ["p.state IN ('current', 'stale')"]
        if prepared.query.include_stale
        else ["p.current", "p.state = 'current'"]
    )
    parameters = {"take": budget + 1}
    for i, term in enumerate(dict.fromkeys(prepared.terms)):
        name = f"term_{i}"
        parameters[name] = term
        if prepared.prefix and term == prepared.terms[-1]:
            expression = f"to_tsquery('simple', quote_literal(:{name}) || ':*')"
        else:
            expression = f"plainto_tsquery('simple', :{name})"
        conditions.append(
            f"EXISTS (SELECT 1 FROM search_text_chunks c WHERE c.page_id = p.page_id AND c.search_vector @@ {expression})"
        )
    for field in ("document_id", "source_id"):
        value = getattr(prepared.query, field)
        if value is not None:
            conditions.append(f"p.{field} = :{field}")
            parameters[field] = value
    if prepared.query.document_type:
        conditions.append("p.source_metadata ->> 'document_type' = :document_type")
        parameters["document_type"] = prepared.query.document_type
    if prepared.query.sort == "source_asc":
        order = "p.source_id, p.document_id, p.page_id"
        if after:
            conditions.append(
                "(p.source_id, p.document_id, p.page_id) > (:after_source, :after_document, :after_page)"
            )
    else:
        # All verified Boolean matches have the same score. page_id breaks ties.
        order = "p.page_id"
        if after:
            conditions.append("p.page_id > :after_page")
    if after:
        parameters.update(zip(("after_source", "after_document", "after_page"), after, strict=True))
    sql = (
        "SELECT p.page_id, p.document_id, p.source_id, p.text_id, p.source_metadata, p.current, p.state "
        "FROM search_pages p WHERE " + " AND ".join(conditions) + f" ORDER BY {order} LIMIT :take"
    )
    return sql, parameters


class PostgresFullTextSearch:
    """Async library API, one result per page and at most 100 verified pages/call.

    load_text(session, version_id, document_id) MUST return a verified immutable
    StoredText using the same session. Access to the corpus must be authorized by
    the caller; query filters and cursors are not ACLs. No repairs/writes happen.
    """

    def __init__(
        self,
        database,
        load_text: Callable[[Any, str, str], Awaitable[StoredText]],
        *,
        candidate_budget: int = 100,
    ):
        if type(candidate_budget) is not int or not 1 <= candidate_budget <= 100:
            raise ValueError("candidate_budget must be 1..100")
        self.database = database
        self.load_text = load_text
        self.candidate_budget = candidate_budget

    async def search(
        self, query: SearchQuery, *, cursor: str | None = None, prefix: bool = False
    ) -> FullTextResult:
        from sqlalchemy import text

        prepared = prepare_text(query, prefix=prefix)
        decoded = decode_cursor(cursor, prepared)
        if not prepared.terms:
            return FullTextResult(
                items=(), next_cursor=None, examined_pages=0, candidate_budget=self.candidate_budget
            )
        after = decoded[0] if decoded else None
        sql, parameters = candidate_sql(prepared, after=after, budget=self.candidate_budget)
        async with self.database.transaction() as session:
            if session.bind.dialect.name != "postgresql":
                raise NotImplementedError(
                    "This adapter requires PostgreSQL; SQLite is not an FTS fallback"
                )
            # First statement on this fresh transaction. Verification and candidate
            # retrieval see the same versions even during concurrent publication.
            await session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            await session.execute(text("SET LOCAL statement_timeout = '10000ms'"))
            snapshot = hashlib.sha256(
                (await session.scalar(text("SELECT pg_current_snapshot()::text"))).encode()
            ).hexdigest()
            if decoded and decoded[1] != snapshot:
                raise StaleSearchCursor("Database visibility changed; restart with cursor=None")
            rows = (await session.execute(text(sql), parameters)).mappings().all()
            items, examined, key = [], 0, after
            for row in rows[: self.candidate_budget]:
                saved = await self.load_text(session, row["text_id"], row["document_id"])
                hit = make_hit(row, saved, prepared)
                examined += 1
                key = (row["source_id"], row["document_id"], row["page_id"])
                if hit:
                    items.append(hit)
                if len(items) == prepared.query.limit:
                    break
            more = len(rows) > examined
            return FullTextResult(
                items=tuple(items),
                next_cursor=encode_cursor(prepared, key, snapshot) if more else None,
                examined_pages=examined,
                candidate_budget=self.candidate_budget,
            )


def backend_fulltext_search(results, *, candidate_budget=100) -> PostgresFullTextSearch:
    """Optional existing Backend bridge; import Backend only when explicitly used."""
    from genealogy_api.services.results import text_of
    from genealogy_matching.models import TextVersion

    async def load_text(session, version_id, document_id):
        version, file, payload = await results._load(session, version_id, document_id)
        value = text_of(payload)
        if value is None:
            raise ValueError("The cited version has no usable OCR text")
        return StoredText(
            version=TextVersion(
                id=version.id,
                document_id=version.document_id,
                page_id=version.page_id,
                source_id=payload["source_snapshot"]["id"],
                text=value,
                sha256=hashlib.sha256(value.encode()).hexdigest(),
            ),
            artifact_sha256=file.sha256,
        )

    return PostgresFullTextSearch(results.database, load_text, candidate_budget=candidate_budget)
