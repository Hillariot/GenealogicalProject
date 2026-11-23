"""Read-only person-name retrieval on C-03.2 GIN indexes; no new schema."""

import base64
import hashlib
import itertools
import json
import re

from .adapters import from_extraction_artifact
from .fulltext import IndexEvidenceError, StaleSearchCursor
from .models import SearchPage
from .person_names import NameSearchConfig, NameSearchResult, iter_page_name_hits, prepare_names
from .postgres import backend_fulltext_search


def names_candidate_sql(prepared, *, after=None, inclusive=False, budget=30):
    parameters = {"take": budget + 1}
    conditions = ["p.text_id IS NOT NULL", "p.source_id IS NOT NULL"]
    conditions += (
        ["p.state IN ('current', 'stale')"]
        if prepared.query.include_stale
        else ["p.current", "p.state = 'current'"]
    )
    patterns = []
    for i, pattern in enumerate(prepared.patterns):
        expressions = []
        for j, term in enumerate(pattern):
            # Tokens have been validated as letters/digits; all tsquery text is bound.
            name = f"name_{i}_{j}"
            parameters[name] = " | ".join("'" + t + "'" for t in sorted(term.lexemes))
            expressions.append(f"to_tsquery('simple', :{name})")
        combined = " && ".join(expressions)
        mention = f"SELECT m.page_id FROM search_mentions m WHERE m.search_vector @@ ({combined})"
        # Retrieve a compact anchor with GIN before checking the other components.
        # MATERIALIZED prevents broad expanded OR predicates from becoming a scan
        # of every OCR chunk. Remaining semijoins use the existing page_id PK.
        anchor = min(range(len(pattern)), key=lambda j: len(pattern[j].lexemes))
        rest = [
            f"EXISTS (SELECT 1 FROM search_text_chunks c WHERE c.page_id=a.page_id AND c.search_vector @@ {e})"
            for j, e in enumerate(expressions)
            if j != anchor
        ]
        ocr = (
            f"WITH name_anchor AS MATERIALIZED (SELECT DISTINCT c.page_id FROM search_text_chunks c WHERE c.search_vector @@ {expressions[anchor]}) "
            + "SELECT a.page_id FROM name_anchor a"
            + (" WHERE " + " AND ".join(rest) if rest else "")
        )
        patterns.append(f"({mention}) UNION ({ocr})")
    for field in ("document_id", "source_id"):
        if getattr(prepared.query, field):
            conditions.append(f"p.{field} = :{field}")
            parameters[field] = getattr(prepared.query, field)
    if prepared.query.document_type:
        conditions.append("p.source_metadata ->> 'document_type' = :document_type")
        parameters["document_type"] = prepared.query.document_type
    if prepared.query.sort == "source_asc":
        order = "p.source_id, p.document_id, p.page_id"
        if after:
            conditions.append(
                f"(p.source_id,p.document_id,p.page_id) {'>=' if inclusive else '>'} (:source,:document,:page)"
            )
    else:
        order = "p.page_id"
        if after:
            conditions.append(f"p.page_id {'>=' if inclusive else '>'} :page")
    if after:
        parameters.update(zip(("source", "document", "page"), after, strict=True))
    sql = (
        "SELECT p.page_id,p.document_id,p.source_id,p.text_id,p.extraction_id,p.correction_ids,p.source_metadata,p.current,p.state FROM search_pages p JOIN ("
        + " UNION ".join(f"({pattern})" for pattern in patterns)
        + ") candidates USING (page_id) WHERE "
        + " AND ".join(conditions)
        + f" ORDER BY {order} LIMIT :take"
    )
    return sql, parameters


def name_cursor(prepared, key, consumed, snapshot):
    return base64.urlsafe_b64encode(
        json.dumps([1, prepared.identity, key, consumed, snapshot]).encode()
    ).decode()


def read_name_cursor(value, prepared):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or len(value) > 2048:
            raise ValueError
        version, identity, key, consumed, snapshot = json.loads(
            base64.b64decode(value, altchars=b"-_", validate=True)
        )
        if (
            version != 1
            or identity != prepared.identity
            or not isinstance(key, list)
            or len(key) != 3
            or any(
                not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", k)
                for k in key
            )
            or type(consumed) is not int
            or not 0 <= consumed <= 2_000_000
            or not isinstance(snapshot, str)
            or not re.fullmatch(r"[a-f0-9]{64}", snapshot)
        ):
            raise ValueError
        return tuple(key), consumed, snapshot
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("Invalid name cursor or changed query/configuration") from exc


class PostgresPersonSearch:
    """Bounded keyset traversal. Ranking scores describe spelling, never identity.

    load_page uses the SAME transaction and verifies immutable text + extraction.
    Caller authorizes corpus access. Cursor is neither an ACL nor a review receipt.
    """

    def __init__(self, database, load_page, *, config=None):
        self.database, self.load_page = database, load_page
        self.config = NameSearchConfig.model_validate((config or NameSearchConfig()).model_dump())

    async def search(self, query, *, cursor=None):
        from sqlalchemy import text

        prepared = prepare_names(query, self.config)
        decoded = read_name_cursor(cursor, prepared)
        after, consumed = decoded[:2] if decoded else (None, 0)
        sql, parameters = names_candidate_sql(
            prepared, after=after, inclusive=bool(consumed), budget=self.config.candidate_budget
        )
        async with self.database.transaction() as session:
            if session.bind.dialect.name != "postgresql":
                raise NotImplementedError("Person retrieval requires PostgreSQL C-03.2 indexes")
            await session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            await session.execute(text("SET LOCAL statement_timeout = '10000ms'"))
            snapshot = hashlib.sha256(
                (await session.scalar(text("SELECT pg_current_snapshot()::text"))).encode()
            ).hexdigest()
            if decoded and decoded[2] != snapshot:
                raise StaleSearchCursor("Database visibility changed; restart name search")
            rows = (await session.execute(text(sql), parameters)).mappings().all()
            hits, examined, pending, next_cursor = [], 0, 0, None
            for row in rows[: self.config.candidate_budget]:
                page = await self.load_page(session, row)
                page = SearchPage.model_validate(page.model_dump())
                v = page.text_version
                if (v.id, v.document_id, v.page_id, v.source_id, v.sha256) != (
                    row["text_id"],
                    row["document_id"],
                    row["page_id"],
                    row["source_id"],
                    row["source_metadata"].get("text_sha256"),
                ):
                    raise IndexEvidenceError(
                        "Indexed source/version/digest differs from saved page"
                    )
                expected_current = row["current"] and row["state"] == "current"
                if page.current != expected_current or (
                    page.dataset is not None
                    and page.dataset.extraction_version_id != row["extraction_id"]
                ):
                    raise IndexEvidenceError("Loaded extraction/current state differs from index")
                key = (row["source_id"], row["document_id"], row["page_id"])
                pending += bool(row["correction_ids"])
                examined += 1
                skip = consumed if key == after else 0
                iterator = iter_page_name_hits(page, prepared)
                # A page may have many occurrences: resume within it without losing hits.
                chunk = list(itertools.islice(iterator, skip, skip + query.limit - len(hits) + 1))
                room = query.limit - len(hits)
                hits.extend(chunk[:room])
                if len(chunk) > room:
                    next_cursor = name_cursor(prepared, key, skip + room, snapshot)
                    break
                next_cursor = (
                    name_cursor(prepared, key, 0, snapshot) if len(rows) > examined else None
                )
                if len(hits) == query.limit:
                    break
            return NameSearchResult(
                items=tuple(hits),
                next_cursor=next_cursor,
                examined_pages=examined,
                candidate_budget=self.config.candidate_budget,
                review_pending_pages=pending,
            )


def backend_person_search(results, *, config=None):
    """Optional bridge to the existing immutable ResultService; no routes/writes."""
    fulltext = backend_fulltext_search(results)

    async def load_page(session, row):
        saved = await fulltext.load_text(session, row["text_id"], row["document_id"])
        metadata = row["source_metadata"]
        page = SearchPage(
            text_version=saved.version,
            text_artifact_sha256=saved.artifact_sha256,
            document_type=metadata.get("document_type"),
            archive_description=metadata.get("archive"),
            current=row["current"] and row["state"] == "current",
        )
        if row["extraction_id"] and not row["correction_ids"]:
            # C-01 joins and validates the immutable B-03 envelope and its evidence.
            artifact = await results.dto(session, row["extraction_id"], row["document_id"])
            structured = from_extraction_artifact(
                artifact.model_dump(mode="json"),
                current=page.current,
                document_type=page.document_type,
            )
            if structured.text_version != saved.version:
                raise IndexEvidenceError("Extraction is not based on the cited OCR version")
            page = SearchPage.model_validate(
                {
                    **page.model_dump(),
                    "dataset": structured.dataset,
                    "source_url": structured.source_url,
                }
            )
        # Pending structured review is NOT substituted into immutable B evidence.
        return page

    return PostgresPersonSearch(results.database, load_page, config=config)
