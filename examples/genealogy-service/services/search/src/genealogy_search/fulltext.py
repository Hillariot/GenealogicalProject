"""Versioned OCR retrieval primitives; normalization never becomes a quotation."""

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from genealogy_matching.models import Digest, TextVersion
from pydantic import Field, model_validator

from .indexing import CHUNK_OVERLAP, MAX_PAGE_CHARACTERS, normalize_index_text
from .models import Analysis, Model, SearchHit, SearchQuery

MAX_QUERY_TERMS = 64
MAX_TOKEN_BYTES = 1000  # Below PostgreSQL's 2047-byte lexeme limit.
SNIPPET_CHARACTERS = 360


class StaleSearchCursor(ValueError):
    """Database visibility changed; restart pagination instead of mixing snapshots."""


class IndexEvidenceError(ValueError):
    """The projection cannot be verified against its immutable text version."""


class StoredText(Model):
    version: TextVersion
    artifact_sha256: Digest


class Highlight(Model):
    """Absolute Python Unicode offsets in the cited text version, not HTML markup."""

    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)
    quote: str = Field(min_length=1)

    @model_validator(mode="after")
    def bounds(self):
        if self.start >= self.end or self.end - self.start != len(self.quote):
            raise ValueError("Highlight differs from its interval")
        return self


class FullTextHit(SearchHit):
    schema_version: Literal["c-03.3"] = "c-03.3"
    highlights: tuple[Highlight, ...] = ()

    @model_validator(mode="after")
    def within_quote(self):
        for span in self.highlights:
            if (
                self.start is None
                or not self.start <= span.start < span.end <= self.end
                or self.quote[span.start - self.start : span.end - self.start] != span.quote
            ):
                raise ValueError("Highlight is outside the verified quotation")
        return self


class FullTextResult(Model):
    schema_version: Literal["c-03.3"] = "c-03.3"
    items: tuple[FullTextHit, ...]
    next_cursor: str | None
    examined_pages: int = Field(ge=0)
    candidate_budget: int = Field(ge=1, le=100)
    # No total count or score interpretation is inferred from a bounded page.


@dataclass(frozen=True)
class PreparedText:
    query: SearchQuery
    terms: tuple[str, ...]
    phrase: bool
    prefix: bool
    literal: str | None

    @property
    def identity(self):
        payload = [self.query.model_dump(mode="json", exclude={"limit"}), self.prefix]
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def prepare_text(query: SearchQuery, *, prefix: bool = False) -> PreparedText:
    query = SearchQuery.model_validate(query.model_dump())
    if type(prefix) is not bool:
        raise ValueError("prefix must be a boolean")
    if query.mode == "fuzzy":
        raise NotImplementedError("Fuzzy text retrieval is not advertised")
    unsupported = set(query.requested_fields()) - {
        "text",
        "document_id",
        "source_id",
        "document_type",
    }
    if unsupported or not query.text:
        raise NotImplementedError(
            f"Full-text retrieval requires text; unsupported fields: {sorted(unsupported)}"
        )
    if query.offset:
        raise ValueError("Use next_cursor for bounded stable pagination; offset must be zero")
    raw = query.text
    try:
        raw.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise ValueError("Query is not valid UTF-8 text") from exc
    if "\x00" in raw:
        raise ValueError("NUL is not valid PostgreSQL query text")
    quoted = len(raw) >= 2 and raw[0] == raw[-1] == '"'
    literal = raw if query.mode == "exact" else None
    phrase = query.mode == "exact" or quoted
    normalized = normalize_index_text(raw[1:-1] if quoted and not literal else raw)
    terms = tuple(normalized.split())
    if len(terms) > MAX_QUERY_TERMS:
        raise ValueError(f"A full-text query supports at most {MAX_QUERY_TERMS} tokens")
    if any(len(t.encode()) > MAX_TOKEN_BYTES or len(t) > CHUNK_OVERLAP for t in terms):
        raise ValueError("A query token exceeds the indexed lexeme bound")
    if prefix and (phrase or not terms or len(terms[-1]) < 3):
        raise ValueError(
            "Prefix search requires normal mode and a final token of at least 3 characters"
        )
    return PreparedText(query, terms, phrase, prefix, literal)


def encode_cursor(prepared: PreparedText, key: tuple[str, ...], snapshot: str) -> str:
    data = json.dumps([1, prepared.identity, list(key), snapshot], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(data).decode()


def decode_cursor(value: str | None, prepared: PreparedText):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or len(value) > 2048:
            raise ValueError
        data = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
        version, identity, key, snapshot = data
        if version != 1 or identity != prepared.identity:
            raise ValueError
        if (
            not isinstance(key, list)
            or len(key) != 3
            or any(not isinstance(k, str) or len(k) > 200 for k in key)
        ):
            raise ValueError
        if not isinstance(snapshot, str) or not re.fullmatch("[0-9a-f]{64}", snapshot):
            raise ValueError
        return tuple(key), snapshot
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError("Invalid cursor or cursor belongs to another query") from exc


def token_spans(text: str):
    """Map each indexed token to its complete ORIGINAL source interval."""

    @lru_cache(maxsize=1024)
    def normalize_token(value):
        return tuple(normalize_index_text(value).split())

    for match in re.finditer(r"\w+", text):
        for token in normalize_token(match[0]):
            yield token, match.start(), match.end()


def verified_matches(text: str, prepared: PreparedText):
    if len(text) > MAX_PAGE_CHARACTERS:
        raise IndexEvidenceError("Saved OCR exceeds the C-03.2 page bound")
    if prepared.literal is not None:
        left = r"(?<!\w)" if re.match(r"\w", prepared.literal[0]) else ""
        right = r"(?!\w)" if re.match(r"\w", prepared.literal[-1]) else ""
        match = re.search(left + re.escape(prepared.literal) + right, text)
        return None if match is None else ((match.start(), match.end()),)
    # Bounded memory even on a 2M-character page; retain only the first occurrence
    # of each query token and a rolling phrase window, not every OCR token.
    if prepared.phrase:
        from collections import deque

        window = deque(maxlen=len(prepared.terms))
        for token, start, end in token_spans(text):
            window.append((token, start, end))
            if token == prepared.terms[-1] and tuple(item[0] for item in window) == prepared.terms:
                return ((window[0][1], window[-1][2]),)
        return None
    found, exact = {}, {}
    for i, term in enumerate(prepared.terms):
        exact.setdefault(term, []).append(i)
    for token, start, end in token_spans(text):
        for i in exact.get(token, ()):
            found.setdefault(i, (start, end))
        if prepared.prefix and token.startswith(prepared.terms[-1]):
            found.setdefault(len(prepared.terms) - 1, (start, end))
        if len(found) == len(prepared.terms):
            return tuple(sorted(set(found.values())))
    return None


def make_hit(row, saved: StoredText, prepared: PreparedText):
    saved = StoredText.model_validate(saved.model_dump())
    version = saved.version
    metadata = row["source_metadata"]
    if (version.id, version.page_id, version.document_id, version.source_id) != (
        row["text_id"],
        row["page_id"],
        row["document_id"],
        row["source_id"],
    ) or version.sha256 != metadata.get("text_sha256"):
        raise IndexEvidenceError("Indexed source/version/digest differs from saved OCR")
    matches = verified_matches(version.text, prepared)
    if not matches:
        return None
    first = matches[0]
    # Keep every excerpt bounded even if a literal/phrase is longer than the excerpt.
    start = max(0, first[0] - 80)
    end = min(len(version.text), start + SNIPPET_CHARACTERS)
    highlights = tuple(
        Highlight(
            start=max(start, a), end=min(end, b), quote=version.text[max(start, a) : min(end, b)]
        )
        for a, b in matches
        if a < end and b > start
    )
    return FullTextHit(
        kind="ocr_text",
        document_id=version.document_id,
        page_id=version.page_id,
        source_id=version.source_id,
        input_version_id=version.id,
        text_sha256=version.sha256,
        text_artifact_sha256=saved.artifact_sha256,
        quote=version.text[start:end],
        start=start,
        end=end,
        highlights=highlights,
        image_url=f"/api/v1/documents/{version.document_id}/pages/{version.page_id}/image",
        text_url=f"/api/v1/documents/{version.document_id}/results/{version.id}",
        archive_description=metadata.get("archive"),
        analysis=Analysis(
            score=100,
            explanations=(
                "Verified literal phrase"
                if prepared.literal
                else "Verified normalized OCR token match",
            ),
            ambiguities=("Text occurrence does not establish a person identity",)
            + (
                ()
                if row["current"] and row["state"] == "current"
                else ("Indexed text snapshot is stale",)
            ),
        ),
        current=row["current"] and row["state"] == "current",
    )
