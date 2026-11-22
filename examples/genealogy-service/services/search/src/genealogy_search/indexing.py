"""Bounded projection preparation. No database, OCR execution or inferred identity."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from genealogy_matching.names import normalize_text

INDEX_VERSION = "c-03.2-1"
CHUNK_SIZE = 16384
CHUNK_OVERLAP = 128
MAX_PAGE_CHARACTERS = 2_000_000
MAX_ENTITIES = 10000
MAX_FACT_BYTES = 8_000_000


@dataclass(frozen=True)
class TextChunk:
    ordinal: int
    start: int
    finish: int
    text: str
    normalized: str


def normalize_index_text(value: str) -> str:
    # Reuse bounded C-01 token normalization; retain long tokens without truncation.
    return " ".join(
        (normalize_text(t).key or "") if len(t) <= 512 else t.casefold()
        for t in re.findall(r"\w+", value)
    )


def chunks(text: str) -> Iterable[TextChunk]:
    if len(text) > MAX_PAGE_CHARACTERS:
        raise ValueError("Page exceeds the supported OCR text bound")
    start, ordinal = 0, 0
    while start < len(text):
        finish = min(len(text), start + CHUNK_SIZE)
        value = text[start:finish]
        yield TextChunk(ordinal, start, finish, value, normalize_index_text(value))
        if finish == len(text):
            break
        start, ordinal = finish - CHUNK_OVERLAP, ordinal + 1


def mention_rows(mentions: list[Mapping[str, Any]], facts: list[Mapping[str, Any]]) -> list[dict]:
    import json

    if len(mentions) > MAX_ENTITIES or len(facts) > MAX_ENTITIES:
        raise ValueError("Page exceeds structured entity bound")
    if len(json.dumps([mentions, facts], ensure_ascii=False).encode()) > MAX_FACT_BYTES:
        raise ValueError("Page exceeds structured projection byte bound")
    ids = {m["id"] for m in mentions}
    if len(ids) != len(mentions) or len({f["id"] for f in facts}) != len(facts):
        raise ValueError("Duplicate structured entity IDs")
    grouped = {mid: [] for mid in ids}
    for fact in facts:
        if fact["subject_id"] not in grouped:
            raise ValueError("Fact has no corresponding mention")
        grouped[fact["subject_id"]].append(dict(fact))
    result = []
    for mention in mentions:
        name = mention["name"]
        effective = name.get("value")
        original = name.get("original") or mention.get("original_text")
        parts = mention.get("parts") or {}

        def key(value):
            return normalize_text(value).key if value else None

        result.append(
            dict(
                mention_id=mention["id"],
                original_name=original,
                effective_name=effective,
                normalized_name=key(effective or original) or "",
                surname=key(parts.get("surname")),
                given_name=key(parts.get("given_name")),
                patronymic=key(parts.get("patronymic")),
                facts=grouped[mention["id"]],
            )
        )
    return result
