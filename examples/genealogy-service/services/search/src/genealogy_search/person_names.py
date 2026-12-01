"""C-03.4 bounded spelling retrieval, reusing C-01; never entity resolution."""

import hashlib
import itertools
import json
import re
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from genealogy_matching.names import (
    CONFUSABLES,
    DEFAULT_DICTIONARY,
    NORMALIZER_VERSION,
    RussianNameNormalizer,
    _personal_inflections,
    normalize_text,
)
from pydantic import Field, model_validator

from .engine import EvidenceAssembler
from .fulltext import MAX_PAGE_CHARACTERS, IndexEvidenceError
from .indexing import MAX_ENTITIES, normalize_index_text
from .models import Analysis, Model, SearchCandidate, SearchHit, SearchPage, SearchQuery

COMPONENTS = ("surname", "given_name", "patronymic")
# One edit only; the alphabet covers Russian and C-01's mixed-script OCR glyphs.
ALPHABET = "абвгдежзийклмнопрстуфхцчшщъыьэюяѵ" + "".join(map(chr, CONFUSABLES))


class NameAlias(Model):
    component: Literal["surname", "given_name", "patronymic"]
    left: str = Field(min_length=2, max_length=64)
    right: str = Field(min_length=2, max_length=64)
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def keys(self):
        for value in (self.left, self.right):
            if normalize_text(value).key != value or not re.fullmatch(r"\w+", value):
                raise ValueError("Aliases require normalized single-token keys")
        if self.left == self.right:
            raise ValueError("Alias must link distinct spellings")
        return self


class NameSearchConfig(Model):
    fuzzy_threshold: float = Field(default=0.8, ge=0.5, le=1)
    min_fuzzy_length: int = Field(default=5, ge=4, le=64, strict=True)
    candidate_budget: int = Field(default=30, ge=1, le=100, strict=True)
    window_tokens: int = Field(default=5, ge=3, le=8, strict=True)
    window_characters: int = Field(default=256, ge=16, le=1024, strict=True)
    max_expansions: int = Field(default=20000, ge=1, le=50000, strict=True)
    aliases: tuple[NameAlias, ...] = Field(default=(), max_length=64)


@dataclass(frozen=True)
class NameTerm:
    role: str
    original: str
    key: str
    # Lexemes are a candidate superset. Every hit is verified using C-01.
    lexemes: frozenset[str]
    aliases: frozenset[str]
    alternative: bool = False


@dataclass(frozen=True)
class PreparedNames:
    query: SearchQuery
    config: NameSearchConfig
    patterns: tuple[tuple[NameTerm, ...], ...]

    @property
    def identity(self):
        value = [
            "c-03.4-2",
            NORMALIZER_VERSION,
            DEFAULT_DICTIONARY.model_dump(mode="json"),
            self.query.model_dump(mode="json", exclude={"limit"}),
            self.config.model_dump(mode="json"),
        ]
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def one_edit(key):
    """Bounded query expansion, independent of the size of the archive."""
    yield key
    for i in range(len(key)):
        yield key[:i] + key[i + 1 :]
        for char in ALPHABET:
            yield key[:i] + char + key[i + 1 :]
        if i + 1 < len(key):
            yield key[:i] + key[i + 1] + key[i] + key[i + 2 :]
    for i in range(len(key) + 1):
        for char in ALPHABET:
            yield key[:i] + char + key[i:]


def prepare_names(query: SearchQuery, config: NameSearchConfig | None = None):
    query = SearchQuery.model_validate(query.model_dump())
    config = NameSearchConfig.model_validate((config or NameSearchConfig()).model_dump())
    unsupported = set(query.requested_fields()) - {
        "text",
        *COMPONENTS,
        "alternative_spellings",
        "document_id",
        "source_id",
        "document_type",
    }
    if unsupported:
        raise NotImplementedError(f"Unsupported name criteria: {sorted(unsupported)}")
    if query.offset:
        raise ValueError("Use a cursor, not offset")
    named = [(role, getattr(query, role)) for role in COMPONENTS if getattr(query, role)]
    if named and query.text:
        raise ValueError("Use labelled components or an unlabelled name text")
    raw_patterns = [named] if named else []
    if query.text:
        raw_patterns.append([("full", t) for t in query.text.split()])
    if len(query.alternative_spellings) > 8:
        raise ValueError("At most 8 alternative name patterns")
    for alternative in query.alternative_spellings:
        words = alternative.split()
        if named and len(words) != len(named):
            raise ValueError(
                "Alternatives replace all supplied components in surname/given/patronymic order"
            )
        raw_patterns.append(
            list(zip([r for r, _ in named], words, strict=True))
            if named
            else [("full", w) for w in words]
        )
    if not raw_patterns:
        raise ValueError("A name criterion is required")
    normalizer = RussianNameNormalizer(fuzzy_threshold=config.fuzzy_threshold)
    patterns, total = [], 0
    for raw in raw_patterns:
        if not 1 <= len(raw) <= 3:
            raise ValueError("Name patterns require 1..3 components")
        terms = []
        for role, original in raw:
            key = normalize_text(original).key
            if not key or not re.fullmatch(r"[^\W_]+", key) or not 2 <= len(key) <= 64:
                raise ValueError("Each component requires one 2..64-character letter/digit token")
            if len(normalize_index_text(original).split()) != 1:
                raise ValueError("Component is not one indexed lexeme")
            aliases = set()
            if query.mode != "exact":
                if role == "given_name" or (role == "full" and len(raw) > 1):
                    aliases.update(
                        v.value
                        for v in normalizer.search_variants(original, component="given_name")
                        if v.kind == "known_variant"
                    )
                for alias in config.aliases:
                    if alias.component == role:
                        if key == alias.left:
                            aliases.add(alias.right)
                        if key == alias.right:
                            aliases.add(alias.left)
            lexemes = {key, *aliases}
            if query.mode == "fuzzy":
                lexemes.update(_personal_inflections(key, role))
                lexemes.update(
                    v.value
                    for v in normalizer.search_variants(original, component=role)
                    if v.kind in {"morphological", "abbreviation", "tentative"}
                )
            if query.mode == "fuzzy" and len(key) >= config.min_fuzzy_length:
                # Fuzzy applies only to the requested spelling, never transitively to aliases.
                lexemes.update(v for v in one_edit(key) if v)
            total += len(lexemes)
            if total > config.max_expansions:
                raise ValueError("Name expansion budget exceeded; narrow the query")
            terms.append(
                NameTerm(
                    role,
                    original,
                    key,
                    frozenset(lexemes),
                    frozenset(aliases),
                    bool(patterns) and bool(named or query.text),
                )
            )
        patterns.append(tuple(terms))
    return PreparedNames(query, config, tuple(patterns))


def compare_term(term, original, prepared):
    key = normalize_index_text(original)
    if key not in term.lexemes:
        return None
    if prepared.query.mode == "exact":
        return (
            (100.0, "name_variant" if term.alternative else "exact_match")
            if original == term.original
            else None
        )
    if key in term.aliases:
        return 94.0, "name_variant"
    if term.alternative and key == term.key:
        return 94.0, "name_variant"
    result = RussianNameNormalizer(fuzzy_threshold=prepared.config.fuzzy_threshold)._compare(
        term.original, original, term.role
    )
    if result.kind in {"exact", "orthographic"}:
        return (
            (100.0, "exact_match") if result.kind == "exact" else (98.0, "historical_normalization")
        )
    if prepared.query.mode == "fuzzy" and result.kind in {"tentative", "abbreviation"}:
        return (70.0 if result.kind == "tentative" else 85.0), "name_variant"
    if (
        result.kind == "fuzzy"
        and prepared.query.mode == "fuzzy"
        and min(len(term.key), len(key)) >= prepared.config.min_fuzzy_length
    ):
        return 100 * result.score, "fuzzy_edit_distance_or_ocr"
    return None


def best_assignment(pattern, tokens, prepared):
    """No token can satisfy two fields. Reordering is spelling evidence only."""
    best = None
    for chosen in itertools.permutations(tokens, len(pattern)):
        compared = [
            compare_term(term, token[0], prepared)
            for term, token in zip(pattern, chosen, strict=True)
        ]
        if all(item is not None for item in compared):
            score = sum(c[0] for c in compared) / len(compared)
            if best is None or score > best[0]:
                best = score, tuple(dict.fromkeys(c[1] for c in compared)), chosen
    return best


def iter_page_name_hits(page: SearchPage, prepared: PreparedNames):
    """Verify two independent channels on ONE bounded, authorized source page.

    Deduplication suppresses an OCR interval only when contained in a matching,
    verified mention span. Equal FIO, different mentions or pages remain separate.
    """
    page = SearchPage.model_validate(page.model_dump())
    version, query = page.text_version, prepared.query
    if len(version.text) > MAX_PAGE_CHARACTERS:
        raise IndexEvidenceError("Page exceeds C-03.2 bound")
    if (not query.include_stale and not page.current) or any(
        (
            query.document_id and query.document_id != version.document_id,
            query.source_id and query.source_id != version.source_id,
            query.document_type and query.document_type != page.document_type,
        )
    ):
        return ()
    assembler, structured, intervals = EvidenceAssembler(), [], []
    if page.dataset:
        if len(page.dataset.mentions) > MAX_ENTITIES or len(page.dataset.facts) > MAX_ENTITIES:
            raise IndexEvidenceError("Structured page exceeds C-03.2 entity bound")
        spans = {s.entity_id: s for s in page.dataset.spans if s.input_version_id == version.id}
        for mention in page.dataset.mentions:
            best = None
            for pattern in prepared.patterns:
                if all(t.role != "full" for t in pattern) and any(
                    getattr(mention.parts, r) for r in COMPONENTS
                ):
                    compared = [
                        compare_term(t, getattr(mention.parts, t.role) or "", prepared)
                        for t in pattern
                    ]
                    if all(c is not None for c in compared):
                        match = (
                            sum(c[0] for c in compared) / len(compared),
                            tuple(dict.fromkeys(c[1] for c in compared)),
                        )
                    else:
                        match = None
                else:
                    values = re.findall(
                        r"\w+", mention.name.value or mention.name.original or mention.original_text
                    )
                    match = best_assignment(pattern, [(v, 0, 0) for v in values[:8]], prepared)
                if match and (best is None or match[0] > best[0]):
                    best = match
            if best:
                span = spans.get(mention.id)
                # EvidenceAssembler checks IDs, source_refs, text, and exact span.
                quote = (
                    version.text[span.start : span.end] if span else mention.source_refs[0].quote
                )
                candidate = SearchCandidate(
                    input_version_id=version.id,
                    mention_id=mention.id,
                    quote=quote,
                    start=span.start if span else None,
                    end=span.end if span else None,
                )
                hit = assembler.assemble(
                    candidate,
                    page,
                    Analysis(
                        score=best[0],
                        explanations=(
                            *best[1],
                            "structured_person_mention_match",
                            *(
                                ("unparsed_name_components",)
                                if not any(getattr(mention.parts, r) for r in COMPONENTS)
                                else ()
                            ),
                        ),
                        ambiguities=("Identity unassessed; equal names do not merge people",)
                        + (
                            (
                                "Name component roles are unverified; supplied fields are token hypotheses",
                            )
                            if not any(getattr(mention.parts, r) for r in COMPONENTS)
                            else ()
                        ),
                    ),
                )
                structured.append(hit)
                if span:
                    intervals.append((span.start, span.end))

    # Cache is local and bounded, including on pages containing many unique words.
    @lru_cache(maxsize=512)
    def relevant(word):
        key = normalize_index_text(word)
        return any(key in term.lexemes for p in prepared.patterns for term in p)

    yield from sorted(structured, key=lambda h: (-h.analysis.score, h.mention_id or ""))
    window, previous_end = deque(maxlen=prepared.config.window_tokens), 0
    seen = set()
    for match in re.finditer(r"\w+", version.text):
        if re.search(r"[.;!?]", version.text[previous_end : match.start()]):
            window.clear()
        previous_end = match.end()
        window.append((match[0], match.start(), match.end()))
        seen = {(a, b) for a, b in seen if a >= window[0][1]}
        if not relevant(match[0]):
            continue
        endings = {}
        for pattern in prepared.patterns:
            tokens = [t for t in window if relevant(t[0])]
            found = best_assignment(pattern, tokens, prepared)
            if not found:
                continue
            score, reasons, chosen = found
            start, end = min(t[1] for t in chosen), max(t[2] for t in chosen)
            # Emit an occurrence only on its last matched token, not repeatedly.
            if (
                end != match.end()
                or (start, end) in seen
                or end - start > prepared.config.window_characters
            ):
                continue
            old = endings.get((start, end))
            if old is None or score > old[0]:
                endings[(start, end)] = (score, reasons)
        for (start, end), (score, reasons) in sorted(endings.items()):
            seen.add((start, end))
            if any(a <= start and end <= b for a, b in intervals):
                continue
            candidate = SearchCandidate(
                input_version_id=version.id, quote=version.text[start:end], start=start, end=end
            )
            yield assembler.assemble(
                candidate,
                page,
                Analysis(
                    score=score,
                    explanations=(*reasons, "ocr_only_match"),
                    ambiguities=("Unlabelled OCR tokens do not establish name roles or identity",),
                ),
            )


def page_name_hits(page: SearchPage, prepared: PreparedNames):
    """Convenience for a supplied page; production consumes the iterator lazily."""
    return tuple(iter_page_name_hits(page, prepared))


class NameSearchResult(Model):
    schema_version: Literal["c-03.4"] = "c-03.4"
    items: tuple[SearchHit, ...]
    next_cursor: str | None
    examined_pages: int = Field(ge=0)
    candidate_budget: int = Field(ge=1, le=100)
    deduplication: str = "Same text version + verified contained span; never by FIO"
    review_pending_pages: int = Field(default=0, ge=0)
    ordering: str = "Page keyset; structured matches by score, then OCR occurrences in text order"
