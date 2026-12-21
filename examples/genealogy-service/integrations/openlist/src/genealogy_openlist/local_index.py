"""Opt-in PostgreSQL index. All writes are explicit maintenance operations."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime

import psycopg
from genealogy_matching.names import RussianNameNormalizer, normalize_text
from genealogy_search.contracts import SearchCapabilities
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ._http import failure
from .extraction import OpenListRecordExtractor
from .local_xml import revisions
from .models import (
    OpenListHit,
    OpenListRecord,
    OpenListRecordRequest,
    OpenListReference,
    OpenListSearchRequest,
    OpenListSearchResult,
    OpenListSnapshot,
    site_provenance,
)

DDL = (
    """CREATE TABLE IF NOT EXISTS snapshots (
        snapshot_id text PRIMARY KEY, metadata jsonb NOT NULL,
        imported_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS active_snapshot (
        singleton boolean PRIMARY KEY CHECK (singleton),
        snapshot_id text NOT NULL REFERENCES snapshots
    )""",
    """CREATE TABLE IF NOT EXISTS revisions (
        snapshot_id text NOT NULL REFERENCES snapshots,
        page_id bigint NOT NULL CHECK (page_id > 0),
        revision_id bigint NOT NULL CHECK (revision_id > 0),
        title text NOT NULL, revision_timestamp timestamptz NOT NULL,
        content text, content_sha256 text, editor text,
        PRIMARY KEY (snapshot_id, page_id, revision_id),
        UNIQUE (snapshot_id, revision_id),
        CHECK ((content IS NULL) = (content_sha256 IS NULL))
    )""",
    """CREATE TABLE IF NOT EXISTS cards (
        snapshot_id text NOT NULL, page_id bigint NOT NULL, revision_id bigint NOT NULL,
        title_key text NOT NULL, names jsonb NOT NULL, dates jsonb NOT NULL, places jsonb NOT NULL,
        is_person boolean NOT NULL, search_text text NOT NULL,
        search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED,
        PRIMARY KEY (snapshot_id, page_id), UNIQUE (snapshot_id, title_key),
        FOREIGN KEY (snapshot_id, page_id, revision_id) REFERENCES revisions
    )""",
    "CREATE INDEX IF NOT EXISTS cards_fts ON cards USING gin (search_vector) WHERE is_person",
)


def title_key(title):
    value = " ".join(title.replace("_", " ").split())
    return value[:1].upper() + value[1:]


def reference(page_id, title):
    return OpenListReference(
        page_id=page_id, title=title, url=f"https://ru.openlist.wiki/index.php?curid={page_id}"
    )


def make_record(row, snapshot, retrieved_at):
    if row["content"] is None:
        raise failure("revision_unavailable", "Archived revision content is unavailable")
    return OpenListRecord(
        source=reference(row["page_id"], row["title"]),
        revision_id=row["revision_id"],
        retrieved_at=retrieved_at,
        revision_timestamp=row["revision_timestamp"],
        namespace=0,
        content=row["content"],
        content_sha256=row["content_sha256"],
        provenance_details=site_provenance(
            row["page_id"], row["revision_id"], revision_editor=row["editor"], snapshot=snapshot
        ),
    )


def index_fields(card):
    names, dates, places, terms = {}, {}, {}, []
    normalizer = RussianNameNormalizer()
    for assertion in card.record.assertions:
        predicate, value = assertion.predicate, assertion.value
        if value.precision == "unknown":
            continue
        if predicate in {"surname", "given_name", "patronymic", "full_name", "alternative_name"}:
            names.setdefault(predicate, []).append(value.model_dump(mode="json"))
            if value.value and len(value.value) <= 512:
                component = (
                    predicate if predicate in {"surname", "given_name", "patronymic"} else "full"
                )
                normalized = normalizer.normalize(value.value, component=component)
                terms.extend([normalized.key, *(variant.value for variant in normalized.variants)])
        if predicate.endswith("_date"):
            dates.setdefault(predicate, []).append(value.model_dump(mode="json"))
            terms.extend(re.findall(r"\b[0-9]{4}\b", value.value or value.original or ""))
        if predicate.endswith("_place") or predicate == "residence":
            places.setdefault(predicate, []).append(value.model_dump(mode="json"))
        if value.value:
            # Limit text indexed from large narrative fields; preserve the complete
            # source and structured values in the revision regardless.
            terms.append(normalize_text(value.value[:512]).key)
    if card.classification == "person":
        terms.append(normalize_text(card.record.source.title).key)
    return names, dates, places, " ".join(dict.fromkeys(t for t in terms if t))


class LocalIndex:
    """Use a separate openlist_* schema, optionally in a separate database."""

    def __init__(self, dsn, schema="openlist_index", timeout_seconds=30):
        if not re.fullmatch(r"openlist_[a-z0-9_]{1,48}", schema):
            raise ValueError("Use a dedicated openlist_* schema")
        self.dsn = dsn
        self.schema = schema
        self.timeout_seconds = timeout_seconds

    @contextmanager
    def connection(self, *, write=False, initialize=False):
        with psycopg.connect(self.dsn, connect_timeout=5, row_factory=dict_row) as conn:
            if initialize:
                conn.execute(
                    sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema))
                )
            if not write:
                conn.execute("SET TRANSACTION READ ONLY")
            conn.execute(
                sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(
                    sql.Identifier(self.schema)
                )
            )
            conn.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (str(int(self.timeout_seconds * 1000)),),
            )
            yield conn

    def initialize(self):
        with self.connection(write=True, initialize=True) as conn:
            for statement in DDL:
                conn.execute(statement)

    def ingest(self, stream, snapshot: OpenListSnapshot, *, extractor=None):
        """Insert a complete, immutable inactive snapshot or roll back all writes."""
        snapshot = OpenListSnapshot.model_validate(snapshot.model_dump())
        extractor = extractor or OpenListRecordExtractor()
        checksum = hashlib.sha256()
        counts = {"pages": 0, "revisions": 0, "persons": 0}
        latest = None
        rows, cards = [], []
        batch_chars = 0
        with self.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO snapshots (snapshot_id, metadata) VALUES (%s, %s)",
                (snapshot.snapshot_id, Jsonb(snapshot.model_dump(mode="json"))),
            )
            with conn.cursor() as cursor:

                def flush():
                    nonlocal batch_chars
                    if rows:
                        cursor.executemany(
                            "INSERT INTO revisions VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", rows
                        )
                        rows.clear()
                    if cards:
                        cursor.executemany(
                            """INSERT INTO cards (snapshot_id,page_id,revision_id,title_key,names,dates,places,is_person,search_text)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            cards,
                        )
                        cards.clear()
                    batch_chars = 0

                for revision in revisions(stream, checksum):
                    if revision is None:
                        if latest is None:
                            continue
                        sid, pid, rid, title, timestamp, content, digest, editor = latest
                        names, dates, places, text = {}, {}, {}, ""
                        person = False
                        if content is not None:
                            record = make_record(
                                dict(
                                    page_id=pid,
                                    revision_id=rid,
                                    title=title,
                                    revision_timestamp=timestamp,
                                    content=content,
                                    content_sha256=digest,
                                    editor=editor,
                                ),
                                snapshot,
                                datetime.now(UTC),
                            )
                            card = extractor.extract(record)
                            person = card.classification == "person"
                            if person:
                                names, dates, places, text = index_fields(card)
                        cards.append(
                            (
                                sid,
                                pid,
                                rid,
                                title_key(title),
                                Jsonb(names),
                                Jsonb(dates),
                                Jsonb(places),
                                person,
                                text,
                            )
                        )
                        counts["pages"] += 1
                        counts["persons"] += int(person)
                        latest = None
                    else:
                        content = revision.content
                        digest = (
                            hashlib.sha256(content.encode()).hexdigest()
                            if content is not None
                            else None
                        )
                        row = (
                            snapshot.snapshot_id,
                            revision.page_id,
                            revision.revision_id,
                            revision.title,
                            revision.timestamp,
                            content,
                            digest,
                            revision.editor,
                        )
                        rows.append(row)
                        batch_chars += len(content or "")
                        counts["revisions"] += 1
                        if latest is None or (row[4], row[2]) > (latest[4], latest[2]):
                            latest = row
                    if len(rows) >= 128 or len(cards) >= 128 or batch_chars >= 4_000_000:
                        flush()
                flush()
            if checksum.hexdigest() != snapshot.archive_sha256:
                raise ValueError("XML checksum differs from the declared snapshot")
            if not counts["pages"]:
                raise ValueError("No mainspace pages were indexed")
        return counts

    def activate(self, snapshot_id):
        """A single transaction switches the pointer, including rollback."""
        with self.connection(write=True) as conn:
            if not conn.execute(
                "SELECT 1 FROM snapshots WHERE snapshot_id=%s", (snapshot_id,)
            ).fetchone():
                raise ValueError("Snapshot is not installed")
            conn.execute(
                """INSERT INTO active_snapshot VALUES (true,%s)
                   ON CONFLICT (singleton) DO UPDATE SET snapshot_id=excluded.snapshot_id""",
                (snapshot_id,),
            )

    @staticmethod
    def active(conn):
        row = conn.execute("SELECT snapshot_id FROM active_snapshot").fetchone()
        if not row:
            raise failure("unavailable", "No Open List snapshot is active")
        return row["snapshot_id"]


class LocalOpenListAdapter:
    """Read-only implementation of the same candidate and record contracts."""

    capabilities = SearchCapabilities(modes=("normal",), fields=("text",))

    def __init__(self, index: LocalIndex):
        self.index = index
        self.cursor_key = secrets.token_bytes(32)

    def _cursor(self, data):
        payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
        return base64.urlsafe_b64encode(
            payload + hmac.digest(self.cursor_key, payload, "sha256")
        ).decode()

    def _decode(self, token):
        try:
            decoded = base64.b64decode(token, altchars=b"-_", validate=True)
            data, signature = decoded[:-32], decoded[-32:]
            if not hmac.compare_digest(signature, hmac.digest(self.cursor_key, data, "sha256")):
                raise ValueError
            return json.loads(data)
        except (ValueError, UnicodeError):
            raise failure("unsupported_query", "Invalid local search cursor") from None

    async def _read(self, function, request):
        try:
            return await asyncio.to_thread(function, request)
        except psycopg.errors.QueryCanceled:
            raise failure("timeout", "Local Open List search timed out", retryable=True) from None
        except psycopg.Error:
            raise failure(
                "unavailable", "Local Open List index is unavailable", retryable=True
            ) from None

    async def search(self, request):
        return await self._read(
            self._search, OpenListSearchRequest.model_validate(request.model_dump())
        )

    def _search(self, request):
        query = request.criteria
        if query.mode != "normal" or query.requested_fields() != ("text",) or len(query.text) > 512:
            raise failure("unsupported_query", "Local candidate retrieval requires literal text")
        terms = normalize_text(query.text).key
        if not terms:
            raise failure("unsupported_query", "Local search requires informative text")
        with self.index.connection() as conn:
            sid = self.index.active(conn)
            offset = 0
            if request.cursor is not None:
                saved_sid, saved_terms, limit, offset = self._decode(request.cursor)
                if (saved_sid, saved_terms, limit) != (sid, terms, query.limit):
                    raise failure(
                        "unsupported_query", "Local snapshot or search changed; restart search"
                    )
            rows = conn.execute(
                """SELECT c.page_id,c.revision_id,r.title
                   FROM cards c JOIN revisions r USING (snapshot_id,page_id,revision_id)
                   WHERE c.snapshot_id=%s AND c.is_person
                     AND c.search_vector @@ plainto_tsquery('simple',%s)
                   ORDER BY ts_rank(c.search_vector,plainto_tsquery('simple',%s)) DESC,c.page_id
                   LIMIT %s OFFSET %s""",
                (sid, terms, terms, query.limit + 1, offset),
            ).fetchall()
            snapshot = OpenListSnapshot.model_validate(
                conn.execute(
                    "SELECT metadata FROM snapshots WHERE snapshot_id=%s", (sid,)
                ).fetchone()["metadata"]
            )
        more = len(rows) > query.limit
        return OpenListSearchResult(
            items=tuple(
                OpenListHit(
                    source=reference(row["page_id"], row["title"]),
                    revision_id=row["revision_id"],
                    snapshot_id=sid,
                )
                for row in rows[: query.limit]
            ),
            next_cursor=self._cursor([sid, terms, query.limit, offset + query.limit])
            if more
            else None,
            truncated=more,
            limitations=(
                f"Archived snapshot {sid} ({snapshot.captured_at.date()}); information may be outdated",
            ),
        )

    async def get_record(self, request):
        return await self._read(
            self._record, OpenListRecordRequest.model_validate(request.model_dump())
        )

    def _record(self, request):
        with self.index.connection() as conn:
            sid = request.snapshot_id or self.index.active(conn)
            selector = sql.SQL("c.page_id=%s" if request.page_id is not None else "c.title_key=%s")
            value = request.page_id if request.page_id is not None else title_key(request.title)
            if request.revision_id is None:
                rows = conn.execute(
                    sql.SQL(
                        """SELECT r.*,s.metadata FROM cards c JOIN revisions r USING (snapshot_id,page_id,revision_id)
                       JOIN snapshots s USING (snapshot_id) WHERE c.snapshot_id=%s AND {}"""
                    ).format(selector),
                    (sid, value),
                ).fetchall()
            else:
                rows = conn.execute(
                    sql.SQL(
                        """SELECT r.*,s.metadata FROM cards c JOIN revisions r USING (snapshot_id,page_id)
                       JOIN snapshots s USING (snapshot_id) WHERE {} AND r.revision_id=%s
                       AND (%s::text IS NULL OR c.snapshot_id=%s)
                       ORDER BY (c.snapshot_id=%s) DESC,s.imported_at DESC"""
                    ).format(selector),
                    (value, request.revision_id, request.snapshot_id, request.snapshot_id, sid),
                ).fetchall()
            if not rows:
                raise failure(
                    "revision_unavailable" if request.revision_id else "not_found",
                    "Page or revision is absent from the local index",
                )
            if len({(row["page_id"], row["content_sha256"]) for row in rows}) != 1:
                raise failure("invalid_response", "Conflicting archived revisions")
            row = rows[0]
            snapshot = OpenListSnapshot.model_validate(row["metadata"])
        return make_record(row, snapshot, datetime.now(UTC))
