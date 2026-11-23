"""C-03.5 bounded, explainable relevance; no identity or kinship inference."""

import base64
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from itertools import islice
from time import monotonic
from typing import Annotated, Literal

from genealogy_matching.models import (
    Digest,
    Fact,
    HistoricalDate,
    Identifier,
    ResearcherConfirmation,
    _date_bound,
)
from genealogy_matching.names import RussianNameNormalizer, normalize_text
from genealogy_matching.relationships.models import ProvenanceRef, RelationshipSpec
from pydantic import Field, model_validator

from .engine import EvidenceAssembler
from .fulltext import IndexEvidenceError, StaleSearchCursor, prepare_text, verified_matches
from .indexing import MAX_ENTITIES, MAX_PAGE_CHARACTERS
from .models import Analysis, Model, SearchCandidate, SearchHit, SearchPage, SearchQuery
from .person_names import NameSearchConfig, iter_page_name_hits, prepare_names

VERSION = "c-03.5-1"
Requirement = Literal["required", "preferred"]
DateSemantic = Literal["birth", "death", "document", "event"]
PlaceSemantic = Literal["birth", "residence", "death", "event", "document"]


class NameCriterion(Model):
    surname: str | None = Field(default=None, min_length=2, max_length=64)
    given_name: str | None = Field(default=None, min_length=2, max_length=64)
    patronymic: str | None = Field(default=None, min_length=2, max_length=64)
    full_name: str | None = Field(default=None, min_length=2, max_length=256)
    alternative_spellings: tuple[Annotated[str, Field(min_length=2, max_length=256)], ...] = Field(
        default=(), max_length=8
    )
    matching_mode: Literal["exact", "normal", "fuzzy"] = "normal"
    requirement: Requirement = "required"

    def query(self):
        return SearchQuery(
            **self.model_dump(exclude={"full_name", "matching_mode", "requirement"}),
            text=self.full_name,
            mode=self.matching_mode,
        )

    @model_validator(mode="after")
    def valid(self):
        prepare_names(self.query())
        return self


class TextCriterion(Model):
    text: str = Field(min_length=1, max_length=10000)
    matching_mode: Literal["normal", "exact"] = "normal"
    requirement: Requirement = "required"

    def prepared(self):
        return prepare_text(SearchQuery(text=self.text, mode=self.matching_mode))

    @model_validator(mode="after")
    def valid(self):
        if not self.prepared().terms:
            raise ValueError("Text criterion needs indexed words")
        return self


class DateCriterion(Model):
    semantic: DateSemantic
    date: HistoricalDate
    requirement: Requirement = "preferred"

    @model_validator(mode="after")
    def numeric(self):
        if self.date.precision != "unknown" and date_interval(self.date, 3) is None:
            raise ValueError("Use a numeric year/date/range or explicit unknown")
        return self


class PlaceCriterion(Model):
    semantic: PlaceSemantic
    value: str = Field(min_length=1, max_length=512)
    requirement: Requirement = "preferred"

    @model_validator(mode="after")
    def informative(self):
        if not normalize_text(self.value).key:
            raise ValueError("Place must have a normalized value")
        return self


class KinshipCriterion(Model):
    # Role of the KNOWN relative with respect to the search occurrence.
    role: Literal["parent", "child", "spouse", "sibling", "adoptive_parent", "adoptive_child"]
    mention_id: Identifier
    parentage: Literal["unknown", "biological"] = "unknown"
    requirement: Requirement = "preferred"

    @model_validator(mode="after")
    def qualifiers(self):
        if self.parentage != "unknown" and self.role not in {"parent", "child"}:
            raise ValueError("Biological qualifier only applies to parent/child")
        return self


class SourceCriterion(Model):
    field: Literal["document_id", "source_id", "document_type", "archive"]
    value: str = Field(min_length=1, max_length=512)
    archive_key: str | None = Field(default=None, min_length=1, max_length=100)
    requirement: Requirement = "required"

    @model_validator(mode="after")
    def valid(self):
        if (self.field == "archive") != (self.archive_key is not None):
            raise ValueError("Only archive criteria need archive_key")
        if not self.value.strip():
            raise ValueError("Source value must not be blank")
        return self


class CombinedQuery(Model):
    schema_version: Literal["c-03.5"] = "c-03.5"
    name: NameCriterion | None = None
    text: TextCriterion | None = None
    dates: tuple[DateCriterion, ...] = Field(default=(), max_length=12)
    places: tuple[PlaceCriterion, ...] = Field(default=(), max_length=12)
    relatives: tuple[KinshipCriterion, ...] = Field(default=(), max_length=12)
    sources: tuple[SourceCriterion, ...] = Field(default=(), max_length=12)
    include_proposed_relationships: bool = False
    include_stale: bool = False
    conflict_policy: Literal["allow_alternatives", "reject"] = "allow_alternatives"
    limit: int = Field(default=20, ge=1, le=100, strict=True)

    @model_validator(mode="after")
    def informative(self):
        if not any((self.name, self.text, self.dates, self.places, self.relatives, self.sources)):
            raise ValueError("At least one criterion is required")
        return self


class PlaceAlias(Model):
    left: str = Field(min_length=1, max_length=512)
    right: str = Field(min_length=1, max_length=512)
    basis: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def distinct(self):
        if not self.basis.strip() or not all(
            normalize_text(v).key for v in (self.left, self.right)
        ):
            raise ValueError("Alias needs informative places and verified basis")
        if normalize_text(self.left).key == normalize_text(self.right).key:
            raise ValueError("Alias must join distinct normalized places")
        return self


class CombinedConfig(Model):
    names: NameSearchConfig = Field(default_factory=NameSearchConfig)
    approximate_years: int = Field(default=3, ge=0, le=100, strict=True)
    place_aliases: tuple[PlaceAlias, ...] = Field(default=(), max_length=64)
    candidate_budget: int = Field(default=30, ge=1, le=100, strict=True)
    hit_budget: int = Field(default=500, ge=1, le=2000, strict=True)
    relationship_budget: int = Field(default=1000, ge=1, le=2000, strict=True)
    input_byte_budget: int = Field(default=16_000_000, ge=1000, le=64_000_000, strict=True)
    response_byte_budget: int = Field(default=1_000_000, ge=4000, le=4_000_000, strict=True)
    time_budget_seconds: float = Field(default=10, gt=0, le=60, allow_inf_nan=False)
    statement_timeout_ms: int = Field(default=5000, ge=1, le=10000, strict=True)

    @property
    def fingerprint(self):
        return digest(
            [
                VERSION,
                self.model_dump(mode="json"),
                WEIGHTS,
                PENALTIES,
                RussianNameNormalizer().dictionary.model_dump(mode="json"),
            ]
        )


# Fixed group caps; each group averages distinct criteria rather than evidence counts.
WEIGHTS = {"name": 40, "text": 15, "date": 20, "place": 10, "relative": 12, "source": 3}
PENALTIES = {"name": 20, "text": 8, "date": 12, "place": 6, "relative": 0, "source": 3}


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class ReadRelationship(Model):
    """Read projection of C-02, never an inferred relationship created by search.

    Backend supplies the actual reviewed revision + decision, with batch freshness.
    A local caller supplying these objects is responsible for authenticating review.
    """

    id: Identifier
    subject_id: Identifier
    object_id: Identifier
    relationship: RelationshipSpec
    status: Literal["confirmed", "proposed", "rejected"]
    current: bool
    source_refs: tuple[ProvenanceRef, ...] = Field(min_length=1)
    revision_id: Identifier | None = None
    decision_id: Identifier | None = None
    confirmation: ResearcherConfirmation | None = None

    @model_validator(mode="after")
    def reviewed(self):
        if self.status == "confirmed" and not (
            all((self.revision_id, self.decision_id)) or self.confirmation
        ):
            raise ValueError("Confirmed search evidence needs the reviewed revision and decision")
        if self.subject_id == self.object_id:
            raise ValueError("Self relationship")
        return self


class RelevanceFactor(Model):
    criterion: str
    kind: Literal["positive", "negative", "missing", "uncertain"]
    description: str
    impact: float = Field(allow_inf_nan=False)
    evidence_ids: tuple[str, ...] = ()
    values: tuple[dict, ...] = ()
    requested: dict = Field(default_factory=dict)


class Relevance(Model):
    score: float = Field(ge=0, le=100, allow_inf_nan=False)
    algorithm_version: Literal["c-03.5-1"] = VERSION
    configuration_sha256: Digest
    positives: tuple[RelevanceFactor, ...] = ()
    negatives: tuple[RelevanceFactor, ...] = ()
    missing: tuple[RelevanceFactor, ...] = ()
    uncertain: tuple[RelevanceFactor, ...] = ()
    explanation: str = "Релевантность поиска, не confidence C-01 и не доказательство идентичности."


class CombinedHit(Model):
    evidence: SearchHit
    relevance: Relevance
    # Keep every alternative/contradiction of this occurrence, including unrequested predicates.
    facts: tuple[Fact, ...] = ()
    relationships: tuple[ReadRelationship, ...] = ()


class CombinedResult(Model):
    schema_version: Literal["c-03.5"] = "c-03.5"
    items: tuple[CombinedHit, ...]
    next_cursor: str | None
    examined_pages: int
    analyzed_candidates: int
    matched_in_pool: int
    candidate_budget: int
    truncated: bool
    truncation_reasons: tuple[str, ...]
    configuration_sha256: Digest
    pool_sha256: Digest
    ordering: str = (
        "score DESC, source_id, document_id, page_id, input_version_id, mention_id, start, end"
    )
    scope: str = "Ранжирование только внутри ограниченного пула; corpus-wide total не вычисляется."


class SearchBudgetExceeded(ValueError):
    """No partially scored result is returned on time/input/relationship overflow."""


@dataclass
class Deadline:
    config: CombinedConfig
    started: float = 0
    input_bytes: int = 0

    def __post_init__(self):
        self.started = monotonic()

    def check(self):
        if monotonic() - self.started >= self.config.time_budget_seconds:
            raise SearchBudgetExceeded("Исчерпан бюджет времени; анализ не завершён")

    def consume(self, value):
        self.check()
        self.input_bytes += len(json.dumps(value, ensure_ascii=False).encode())
        if self.input_bytes > self.config.input_byte_budget:
            raise SearchBudgetExceeded("Исчерпан бюджет входных данных; сузьте запрос")


def date_interval(value: HistoricalDate, approximate_years):
    if value.precision == "unknown":
        return None
    lo, hi = (
        (value.earliest, value.latest) if value.precision == "range" else (value.value, value.value)
    )
    a = _date_bound(lo, calendar=value.calendar)
    b = _date_bound(hi, upper=True, calendar=value.calendar)
    if not a or not b:
        return None
    if value.precision == "approximate":
        a, b = (
            (max(1, a[0] - approximate_years), 1, 1),
            (min(9999, b[0] + approximate_years), 12, 31),
        )
    return a, b


def place_match(left, right, config):
    a, b = normalize_text(left).key, normalize_text(right).key
    if a == b:
        return 1.0
    return (
        0.8
        if any(
            {a, b} == {normalize_text(p.left).key, normalize_text(p.right).key}
            for p in config.place_aliases
        )
        else 0.0
    )


def relationship_matches(edge, candidate_id, criterion):
    if edge.relationship.kind in {"spouse", "sibling"}:
        match = edge.relationship.kind == criterion.role and {edge.subject_id, edge.object_id} == {
            candidate_id,
            criterion.mention_id,
        }
    else:
        inverse = criterion.role in {"parent", "adoptive_parent"}
        kind = "adoptive_parent" if criterion.role.startswith("adoptive_") else "parent"
        subject, target = (
            (criterion.mention_id, candidate_id)
            if inverse
            else (candidate_id, criterion.mention_id)
        )
        match = edge.relationship.kind == kind and (edge.subject_id, edge.object_id) == (
            subject,
            target,
        )
        if criterion.role not in {"parent", "child", "adoptive_parent", "adoptive_child"}:
            match = False
    return match and (
        criterion.parentage == "unknown" or edge.relationship.parentage == "biological"
    )


def unique_criteria(values):
    return tuple(
        {digest(v.model_dump(mode="json")): v for v in values}.get(k)
        for k in sorted({digest(v.model_dump(mode="json")) for v in values})
    )


def hit_key(hit):
    h = hit.evidence
    return (
        -hit.relevance.score,
        h.source_id,
        h.document_id,
        h.page_id,
        h.input_version_id,
        h.mention_id or "",
        h.start if h.start is not None else -1,
        h.end if h.end is not None else -1,
    )


def occurrence_key(hit):
    return (hit.input_version_id, hit.mention_id, hit.start, hit.end, hit.quote)


def page_seeds(page, query, config, deadline):
    """Reuse C-03.4 names and verified C-03.1 assembly, without a person registry."""
    named = {}
    if query.name:
        nq = query.name.query().model_copy(update={"include_stale": query.include_stale})
        for hit in iter_page_name_hits(page, prepare_names(nq, config.names)):
            deadline.check()
            key = occurrence_key(hit)
            named[key] = hit
            if len(named) > config.hit_budget:
                break
    if query.name and query.name.requirement == "required":
        yield from ((h, h.analysis.score / 100) for h in named.values())
        return
    assembler = EvidenceAssembler()
    if page.dataset:
        spans = {s.entity_id: s for s in page.dataset.spans}
        for mention in sorted(page.dataset.mentions, key=lambda m: m.id):
            deadline.check()
            span = spans.get(mention.id)
            h = assembler.assemble(
                SearchCandidate(
                    input_version_id=page.text_version.id,
                    mention_id=mention.id,
                    quote=page.text_version.text[span.start : span.end]
                    if span
                    else mention.source_refs[0].quote,
                    start=span.start if span else None,
                    end=span.end if span else None,
                ),
                page,
                Analysis(
                    score=0,
                    explanations=("Кандидат текущего индекса; идентичность не установлена.",),
                ),
            )
            matched = named.pop(occurrence_key(h), None)
            yield matched or h, matched.analysis.score / 100 if matched else 0
    yield from ((h, h.analysis.score / 100) for h in named.values())
    if not named and not (page.dataset and page.dataset.mentions) and page.text_version.text:
        matches = (
            verified_matches(page.text_version.text, query.text.prepared()) if query.text else None
        )
        start = max(0, matches[0][0] - 80) if matches else 0
        end = min(len(page.text_version.text), start + 360)
        h = assembler.assemble(
            SearchCandidate(
                input_version_id=page.text_version.id,
                quote=page.text_version.text[start:end],
                start=start,
                end=end,
            ),
            page,
            Analysis(score=0, explanations=("Свидетельство страницы; персона не установлена.",)),
        )
        yield h, 0


def candidate_mention_ids(pages, query, config, deadline):
    """C-02 reads only actual bounded candidates, including required-name checks."""
    mids, seen = set(), set()
    for page in sorted(
        pages,
        key=lambda p: (
            p.text_version.source_id,
            p.text_version.document_id,
            p.text_version.page_id,
        ),
    ):
        for hit, _ in page_seeds(page, query, config, deadline):
            key = occurrence_key(hit)
            if key in seen:
                continue
            if len(seen) >= config.hit_budget:
                return mids
            seen.add(key)
            if hit.mention_id:
                mids.add(hit.mention_id)
    return mids


def score_hit(hit, name_credit, page, query, config, edges, text_matches, deadline):
    deadline.check()
    facts = (
        tuple(
            sorted(
                (f for f in page.dataset.facts if f.subject_id == hit.mention_id),
                key=lambda f: f.id,
            )
        )
        if page.dataset
        else ()
    )
    related = tuple(
        sorted(
            (e for e in edges if hit.mention_id in {e.subject_id, e.object_id}), key=lambda e: e.id
        )
    )
    factors, accepted = [], True

    def assess(
        code,
        group,
        requirement,
        credits=(),
        conflicting=(),
        missing=(),
        values=(),
        ids=(),
        uncertain=False,
        count=1,
        unknown_match=False,
        requested=None,
        detail="",
    ):
        nonlocal accepted
        best = max(credits, default=0)
        conflict = bool(conflicting)
        if requirement == "required" and (
            not best or (conflict and query.conflict_policy == "reject")
        ):
            accepted = False
        if best:
            factors.append(
                RelevanceFactor(
                    criterion=code,
                    requested=requested or {},
                    kind="missing" if unknown_match else ("uncertain" if uncertain else "positive"),
                    description=(
                        f"{code}: неизвестное значение; отсутствие данных не усиливает релевантность"
                        if unknown_match
                        else f"{code}: найден совместимый признак"
                    )
                    + (
                        "; uncertain, косвенное или неподтверждённое свидетельство"
                        if uncertain
                        else ""
                    )
                    + ("; " + detail if detail else ""),
                    impact=0 if unknown_match else WEIGHTS[group] * best / count,
                    evidence_ids=tuple(sorted(set(ids))),
                    values=tuple(values),
                )
            )
        if conflict:
            factors.append(
                RelevanceFactor(
                    criterion=code,
                    requested=requested or {},
                    kind="negative",
                    description=f"{code}: сохранены несовместимые/альтернативные значения; личность не опровергается автоматически",
                    impact=-PENALTIES[group] / count,
                    evidence_ids=tuple(sorted(set(ids))),
                    values=tuple(conflicting),
                )
            )
        if missing or not (best or conflict):
            factors.append(
                RelevanceFactor(
                    criterion=code,
                    requested=requested or {},
                    kind="missing",
                    impact=0,
                    description=f"{code}: отсутствуют сопоставимые сведения; неизвестное не считается противоречием",
                    values=tuple(missing),
                )
            )

    if query.name:
        labels = {
            "exact_match": "буквальное совпадение",
            "historical_normalization": "совпадение после нормализации исторической орфографии",
            "name_variant": "явно разрешённый вариант имени",
            "fuzzy_edit_distance_or_ocr": "нечёткое сходство или OCR-гипотеза C-01",
            "unparsed_name_components": "роли компонентов имени не размечены",
            "ocr_only_match": "совпадение токенов OCR, идентичность не установлена",
        }
        assess(
            "ФИО",
            "name",
            query.name.requirement,
            [name_credit] if name_credit else (),
            conflicting=({"original_name": hit.original_name},)
            if not name_credit and hit.original_name
            else (),
            values=(
                {"original_name": hit.original_name, "spelling_factors": hit.analysis.explanations},
            ),
            uncertain=hit.mention_id is None
            or "unparsed_name_components" in hit.analysis.explanations,
            requested=query.name.model_dump(mode="json"),
            detail="; ".join(labels[c] for c in hit.analysis.explanations if c in labels),
        )
    if query.text:
        # Page context is indirect for a mention; never attach page words as a personal fact.
        assess(
            "Текст страницы",
            "text",
            query.text.requirement,
            [0.5 if hit.mention_id else 1] if text_matches else (),
            conflicting=({"text_sha256": page.text_version.sha256},) if not text_matches else (),
            values=tuple(
                {"start": a, "end": b, "quote": page.text_version.text[a:b]}
                for a, b in (text_matches or ())
            ),
            uncertain=bool(hit.mention_id),
            requested=query.text.model_dump(mode="json"),
        )
    dates = unique_criteria(query.dates)
    for i, criterion in enumerate(dates):
        values = [f for f in facts if f.predicate == criterion.semantic + "_date"]
        credits, conflicts, missing = [], [], []
        wanted = date_interval(criterion.date, config.approximate_years)
        for f in values:
            raw = f.model_dump(mode="json")
            try:
                d = HistoricalDate(**f.value.model_dump(), calendar=f.calendar)
                actual = date_interval(d, config.approximate_years)
            except ValueError:
                missing.append(raw)
                continue
            if criterion.date.precision == "unknown":
                (credits if d.precision == "unknown" else conflicts).append(
                    1 if d.precision == "unknown" else raw
                )
            elif actual is None or (criterion.date.calendar != d.calendar):
                missing.append(raw)
            elif max(wanted[0], actual[0]) <= min(wanted[1], actual[1]):
                exact = (
                    d.precision == criterion.date.precision == "exact"
                    and d.value == criterion.date.value
                )
                credits.append(1 if exact else 0.8)
            else:
                conflicts.append(raw)
        if not values and criterion.date.precision == "unknown":
            credits.append(1)
        assess(
            f"Дата {criterion.semantic} [{i}]",
            "date",
            criterion.requirement,
            credits,
            conflicts,
            missing,
            values=[f.model_dump(mode="json") for f in values],
            ids=[f.id for f in values],
            count=len(dates),
            unknown_match=criterion.date.precision == "unknown",
            requested=criterion.model_dump(mode="json"),
        )
    places = unique_criteria(query.places)
    for i, criterion in enumerate(places):
        predicates = (
            {"residence_place", "residence"}
            if criterion.semantic == "residence"
            else {criterion.semantic + "_place"}
        )
        values = [f for f in facts if f.predicate in predicates]
        credits, conflicts, missing = [], [], []
        for f in values:
            if f.value.value is None or f.value.precision == "unknown":
                missing.append(f.model_dump(mode="json"))
                continue
            credit = place_match(criterion.value, f.value.value, config)
            if credit:
                credits.append(credit)
            else:
                conflicts.append(f.model_dump(mode="json"))
        assess(
            f"Место {criterion.semantic} [{i}]",
            "place",
            criterion.requirement,
            credits,
            conflicts,
            missing,
            values=[f.model_dump(mode="json") for f in values],
            ids=[f.id for f in values],
            count=len(places),
            requested=criterion.model_dump(mode="json"),
        )
    relatives = unique_criteria(query.relatives)
    for i, criterion in enumerate(relatives):
        matches = [e for e in related if relationship_matches(e, hit.mention_id, criterion)]
        confirmed = [e for e in matches if e.status == "confirmed" and e.current]
        proposed = [
            e
            for e in matches
            if e.status == "proposed" and e.current and query.include_proposed_relationships
        ]
        best = confirmed or proposed
        # Required kinship always needs confirmed, current evidence, even in exploratory mode.
        req = criterion.requirement
        if req == "required" and not confirmed:
            accepted = False
        assess(
            f"Родственник {criterion.role} {criterion.mention_id} [{i}]",
            "relative",
            "preferred",
            [1] if confirmed else ([0.25] if proposed else ()),
            values=[e.model_dump(mode="json") for e in matches],
            ids=[e.id for e in best],
            uncertain=not bool(confirmed),
            count=len(relatives),
            requested=criterion.model_dump(mode="json"),
        )
    sources = unique_criteria(query.sources)
    for i, criterion in enumerate(sources):
        actual = (
            (page.archive_description or {}).get(criterion.archive_key)
            if criterion.field == "archive"
            else page.document_type
            if criterion.field == "document_type"
            else getattr(page.text_version, criterion.field)
        )
        match = actual is not None and (
            actual == criterion.value
            if criterion.field in {"document_id", "source_id", "document_type"}
            else normalize_text(str(actual)).key == normalize_text(criterion.value).key
        )
        assess(
            f"Источник {criterion.field}:{criterion.archive_key or ''} [{i}]",
            "source",
            criterion.requirement,
            [1] if match else (),
            conflicting=({"actual": actual},) if actual is not None and not match else (),
            values=({"actual": actual},),
            count=len(sources),
            requested=criterion.model_dump(mode="json"),
        )
    # Explicit contradiction links remain visible even when their predicate wasn't requested.
    for f in facts:
        if f.contradicts_ids:
            factors.append(
                RelevanceFactor(
                    criterion="Противоречие источника",
                    kind="negative",
                    impact=0,
                    description=f"Факт {f.id} противоречит {', '.join(f.contradicts_ids)}; сохранены обе версии",
                    evidence_ids=(f.id, *f.contradicts_ids),
                )
            )
    if not accepted:
        return None
    parts = {
        kind: tuple(f for f in factors if f.kind == kind)
        for kind in ("positive", "negative", "missing", "uncertain")
    }
    score = round(max(0, min(100, sum(f.impact for f in factors))), 6)
    relevance = Relevance(
        score=score,
        configuration_sha256=config.fingerprint,
        positives=parts["positive"],
        negatives=parts["negative"],
        missing=parts["missing"],
        uncertain=parts["uncertain"],
    )
    # Mirror the final relevance in the legacy evidence envelope; original source confidence is untouched.
    evidence = hit.model_copy(
        update={
            "analysis": Analysis(
                score=score,
                explanations=(relevance.explanation, *[f.description for f in factors]),
                ambiguities=(
                    "Поиск не подтверждает идентичность и не создаёт родственных фактов.",
                ),
                contradictions=tuple(f.description for f in relevance.negatives),
            )
        }
    )
    return CombinedHit(evidence=evidence, relevance=relevance, facts=facts, relationships=related)


def rank_pages(
    pages, query, config=None, *, relationships=(), deadline=None, candidate_truncated=False
):
    """Analyze a prebounded pool. Production passes verified pages in one snapshot."""
    query = CombinedQuery.model_validate(query.model_dump())
    config = CombinedConfig.model_validate((config or CombinedConfig()).model_dump())
    deadline = deadline or Deadline(config)
    pages = tuple(islice(iter(pages), config.candidate_budget + 1))
    if len(pages) > config.candidate_budget:
        raise SearchBudgetExceeded("Пул страниц превышает candidate_budget")
    relationships = tuple(islice(iter(relationships), config.relationship_budget + 1))
    if len(relationships) > config.relationship_budget:
        raise SearchBudgetExceeded("Исчерпан бюджет отношений; анализ не завершён")
    relationships = tuple(ReadRelationship.model_validate(e.model_dump()) for e in relationships)
    deadline.consume([e.model_dump(mode="json") for e in relationships])
    edges_by_id = {e.id: e for e in relationships}
    if len(edges_by_id) != len(relationships):
        raise ValueError("Duplicate relationship IDs")
    all_link_ids = set(edges_by_id)
    grouped = defaultdict(list)
    for e in relationships:
        grouped[e.subject_id].append(e)
        grouped[e.object_id].append(e)
    hits, seen, examined, analyzed, reasons, manifests = [], set(), 0, 0, [], []
    if candidate_truncated:
        reasons.append("Достигнут лимит страниц-кандидатов; выдача ранжирована только внутри пула")
    for supplied in sorted(
        pages,
        key=lambda p: (
            p.text_version.source_id,
            p.text_version.document_id,
            p.text_version.page_id,
        ),
    ):
        deadline.consume(supplied.model_dump(mode="json"))
        page = SearchPage.model_validate(supplied.model_dump())
        if len(page.text_version.text) > MAX_PAGE_CHARACTERS or (
            page.dataset
            and (
                len(page.dataset.mentions) > MAX_ENTITIES or len(page.dataset.facts) > MAX_ENTITIES
            )
        ):
            raise IndexEvidenceError("Page exceeds the existing C-03.2 index bounds")
        if not query.include_stale and not page.current:
            continue
        examined += 1
        manifests.append(page.model_dump(mode="json"))
        all_link_ids.update(e.id for e in page.confirmed_links)
        if len(all_link_ids) > config.relationship_budget:
            raise SearchBudgetExceeded("Исчерпан бюджет отношений C-02 страницы")
        local_edges = dict(edges_by_id)
        # Existing validated C-02 ConfirmedKinship assertions are also accepted offline.
        for e in page.confirmed_links:
            local_edges.setdefault(
                e.id,
                ReadRelationship(
                    id=e.id,
                    subject_id=e.subject_id,
                    object_id=e.object_id,
                    relationship=e.relationship,
                    status="confirmed",
                    current=page.current,
                    source_refs=e.source_refs,
                    confirmation=e.confirmation,
                ),
            )
        matches = (
            verified_matches(page.text_version.text, query.text.prepared()) if query.text else None
        )
        for hit, credit in page_seeds(page, query, config, deadline):
            key = occurrence_key(hit)
            if key in seen:
                continue
            seen.add(key)
            if analyzed >= config.hit_budget:
                reasons.append(
                    "Достигнут лимит анализируемых совпадений; весь пул не проанализирован"
                )
                break
            analyzed += 1
            # Batch loaded once; no corpus-wide JOIN or per-edge IO.
            edges = {e.id: e for e in grouped.get(hit.mention_id, ())}
            edges.update(
                {
                    e.id: e
                    for e in local_edges.values()
                    if e.id not in edges_by_id and hit.mention_id in {e.subject_id, e.object_id}
                }
            )
            ranked = score_hit(
                hit, credit, page, query, config, tuple(edges.values()), matches, deadline
            )
            if ranked:
                hits.append(ranked)
        if reasons and analyzed >= config.hit_budget:
            break
    deadline.check()
    hits.sort(key=hit_key)
    pool = digest(
        [
            query.model_dump(mode="json", exclude={"limit"}),
            config.fingerprint,
            manifests,
            [e.model_dump(mode="json") for e in sorted(relationships, key=lambda e: e.id)],
        ]
    )
    return hits, examined, analyzed, tuple(dict.fromkeys(reasons)), pool


def paginate(
    hits, query, config, *, pool, examined, analyzed, reasons=(), cursor=None, snapshot="offline"
):
    offset = 0
    if cursor:
        try:
            if not isinstance(cursor, str) or len(cursor) > 2048:
                raise ValueError
            version, old_pool, old_snapshot, offset = json.loads(
                base64.b64decode(cursor, altchars=b"-_", validate=True)
            )
            if version != VERSION or old_pool != pool or old_snapshot != snapshot:
                raise StaleSearchCursor(
                    "Изменились запрос, настройки, данные или snapshot; начните поиск заново"
                )
            if type(offset) is not int or not 0 <= offset < len(hits):
                raise ValueError
        except (ValueError, TypeError) as exc:
            if isinstance(exc, StaleSearchCursor):
                raise
            raise ValueError("Некорректный курсор комбинированного поиска") from exc
    items = list(hits[offset : offset + query.limit])
    response_reasons = list(reasons)
    while True:
        next_offset = offset + len(items)
        token = (
            base64.urlsafe_b64encode(
                json.dumps([VERSION, pool, snapshot, next_offset]).encode()
            ).decode()
            if next_offset < len(hits)
            else None
        )
        result = CombinedResult(
            items=tuple(items),
            next_cursor=token,
            examined_pages=examined,
            analyzed_candidates=analyzed,
            matched_in_pool=len(hits),
            candidate_budget=config.candidate_budget,
            truncated=bool(response_reasons),
            truncation_reasons=tuple(response_reasons),
            configuration_sha256=config.fingerprint,
            pool_sha256=pool,
        )
        if len(result.model_dump_json().encode()) <= config.response_byte_budget:
            return result
        if len(items) <= 1:
            raise SearchBudgetExceeded(
                "Одно совпадение превышает бюджет ответа; анализ не выдан частично"
            )
        items.pop()
        if len(response_reasons) == len(reasons):
            response_reasons.append(
                "Размер страницы ответа ограничен response_byte_budget; продолжение доступно через cursor"
            )


def combined_search(pages, query, config=None, *, relationships=(), cursor=None):
    config = config or CombinedConfig()
    deadline = Deadline(config)
    hits, examined, analyzed, reasons, pool = rank_pages(
        pages, query, config, relationships=relationships, deadline=deadline
    )
    result = paginate(
        hits,
        query,
        config,
        pool=pool,
        examined=examined,
        analyzed=analyzed,
        reasons=reasons,
        cursor=cursor,
    )
    deadline.check()
    return result
