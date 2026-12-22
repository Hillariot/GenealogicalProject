"""In-memory inverted blocking index and a replaceable candidate-source protocol."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Literal, Protocol

from pydantic import ConfigDict, Field

from .models import Model
from .names import RussianNameNormalizer, normalize_text
from .preparation import PreparedRecord
from .ranking import (
    ALGORITHM_VERSION,
    CandidateMatch,
    Explanation,
    ScoreConfig,
    _age_periods,
    compare_records,
    evidence,
    period,
)


def name_search_relevance(query: PreparedRecord, candidate: PreparedRecord) -> Explanation | None:
    """Explicit name search: all submitted name tokens need a supported reading.

    Blocking keys merely retrieve a bounded pool. A common trigram or fact is
    insufficient to include an unrelated name in that pool's result count.
    """
    normalizer = RussianNameNormalizer()
    roles = ("surname", "given_name", "patronymic")
    parts = candidate.record.mention.parts
    role_keys = {normalize_text(getattr(parts, role)).key: role for role in roles}

    def tokens(value):
        return (normalize_text(value).key or "").split()

    def compare(left, right, role):
        if left == right and _informative(left):
            return 3
        if len(left) == 1:
            return int(right.startswith(left))
        if not (_informative(left) and _informative(right)):
            return 0
        match = normalizer._compare(left, right, role)
        if match.kind in {"exact", "orthographic"}:
            return 3
        if match.kind in {"dictionary", "tentative", "abbreviation"}:
            return 2
        if match.kind == "fuzzy" or any(
            v.kind == "ocr" and v.value == target.key
            for source, target in ((match.left, match.right), (match.right, match.left))
            for v in source.variants
        ):
            return 1
        return 0

    def alignment(left, right):
        if not any(_informative(t) for t in left) or len(left) > len(right):
            return 0
        options = [
            sorted(
                [(compare(token, value, role), i) for i, (value, role) in enumerate(right)],
                reverse=True,
            )
            for token in left
        ]
        assigned = {}

        def place(i, seen):
            for quality, j in options[i]:
                if not quality or j in seen:
                    continue
                seen.add(j)
                if j not in assigned or place(assigned[j], seen):
                    assigned[j] = i
                    return True
            return False

        for i in sorted(range(len(left)), key=lambda i: sum(q > 0 for q, _ in options[i])):
            if not place(i, set()):
                return 0
        return min(next(q for q, k in options[i] if k == j) for j, i in assigned.items())

    def labelled(value):
        return [(token, role_keys.get(token, "full")) for token in tokens(value)]

    primary = labelled(candidate.name.original)
    forms = [(primary, (), False)]
    explicit = [(t, r) for r in roles for t in tokens(getattr(parts, r))]
    if explicit:
        forms.append((explicit, (), False))
    forms.extend(
        (labelled(v.original), (), True) for v in candidate.record.mention.alternative_names
    )
    for fact in candidate.record.facts:
        if (
            fact.predicate in {"maiden_surname", "married_surname"}
            and fact.value.precision == "exact"
            and not fact.contradicts_ids
            and fact.value.original
            and len(fact.value.original) <= 120
        ):
            surname = [(t, "surname") for t in tokens(fact.value.original)]
            forms.append((surname, (fact,), True))
            if any(r == "surname" for _, r in explicit):
                forms.append(
                    (surname + [(t, r) for t, r in explicit if r != "surname"], (fact,), True)
                )

    queries = [
        tokens(query.name.original),
        *(tokens(v.original) for v in query.record.mention.alternative_names),
    ]
    query_parts = query.record.mention.parts
    best = None
    for form, facts, variant in forms:
        if any(
            not alignment(
                tokens(getattr(query_parts, role)), [(t, r) for t, r in form if r in {role, "full"}]
            )
            for role in roles
            if getattr(query_parts, role)
        ):
            continue
        quality = max((alignment(q, form) for q in queries), default=0)
        if quality and (best is None or quality > best[0]):
            best = quality, facts, variant
    if best is None:
        return None
    quality, facts, variant = best
    code = (
        "SEARCH_NAME_EXACT"
        if quality == 3
        else "SEARCH_NAME_VARIANT"
        if quality == 2
        else "SEARCH_NAME_FUZZY"
    )
    return Explanation(
        code=code,
        description={
            "SEARCH_NAME_EXACT": "Совпали все введённые компоненты имени с учётом нормализации написания.",
            "SEARCH_NAME_VARIANT": "Найден словарный или исторический вариант компонентов имени.",
            "SEARCH_NAME_FUZZY": "Возможное совпадение компонентов с учётом опечатки, инициала или ошибки OCR.",
        }[code]
        + (" Использован вариант имени из источника." if variant else ""),
        kind="positive" if quality == 3 else "uncertain",
        evidence=evidence(candidate, facts),
    )


class SearchConfig(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    max_candidates: int = Field(default=100, ge=1)
    max_results: int = Field(default=20, ge=1)
    min_score: float = Field(default=0, ge=0, le=100)
    order: Literal["score_desc_id_asc", "id_asc"] = "score_desc_id_asc"
    empty_query: Literal["empty", "error"] = "empty"
    ambiguous_query: Literal["bounded", "empty", "error"] = "bounded"


class CandidateBatch(Model):
    records: tuple[PreparedRecord, ...]
    pool_size: int
    postings_visited: int
    truncated: bool


class CandidateSource(Protocol):
    def candidates(self, query: PreparedRecord, config: SearchConfig) -> CandidateBatch: ...


def _informative(text):
    return bool(text and re.search(r"[а-яa-zѵ]{2}", text))


def _key(value):
    # The name normalizer's documented bound also applies to indexed attributes.
    return normalize_text(value).key if value and len(value) <= 512 else None


class CollectionCandidateSource:
    """Build once, query repeatedly. OR blocking retains records with missing fields.

    Exact tokens, spelling/dictionary/OCR variants, trigrams and attribute buckets
    vote independently. Posting frequency reduces the weight of common keys.
    Detailed comparisons alone are capped; common postings may still be O(N).
    Records are copied at construction, so external changes cannot stale the index.
    """

    def __init__(
        self,
        records: Iterable[PreparedRecord],
        *,
        normalizer: RussianNameNormalizer | None = None,
        score_config: ScoreConfig | None = None,
    ):
        self.normalizer = normalizer or RussianNameNormalizer()
        self.score_config = score_config or ScoreConfig()
        self._records = {}
        self._index = defaultdict(set)
        for record in records:
            record = PreparedRecord.model_validate(record.model_dump())
            mid = record.record.mention.id
            if mid in self._records:
                raise ValueError("Duplicate candidate ID: " + mid)
            if record.dictionary_version != self.normalizer.dictionary.version:
                raise ValueError("Dictionary version differs from index normalizer")
            self._records[mid] = record
            for key in self.blocking_keys(record):
                self._index[key].add(mid)

    def blocking_keys(self, record):
        keys = set()
        names = [record.name, record.surname, record.given_name, record.patronymic]
        names.extend(
            self.normalizer.normalize(v.original) for v in record.record.mention.alternative_names
        )
        names.extend(
            self.normalizer.normalize(f.value.original, component="surname")
            for f in record.record.facts
            if f.predicate in {"maiden_surname", "married_surname"}
            and f.value.precision == "exact"
            and not f.contradicts_ids
            and f.value.original
            and len(f.value.original) <= 120
        )
        for name in names:
            for variant in name.variants:
                for token in variant.value.split():
                    if not _informative(token):
                        continue
                    keys.add(("token", token))
                    if len(token) >= 3:
                        keys.update(("gram", token[i : i + 3]) for i in range(len(token) - 2))
        # Birth and age-derived periods share a blocking family; missing names
        # can still be found without scanning records outside the inverted index.
        for interval, _ in _age_periods(record, self.score_config):
            keys.update(
                ("birth_period", str(y)) for y in range(interval[0] // 10, interval[1] // 10 + 1)
            )
        for fact in record.record.facts:
            if fact.related_mention_id:
                keys.add(("relative_id", fact.related_mention_id))
            if fact.predicate in {"birth_date", "death_date", "document_date"}:
                p = period(fact, self.score_config)
                if p:
                    if fact.predicate == "birth_date":
                        keys.update(
                            ("birth_period", str(y))
                            for y in range(p[0][0] // 10, p[1][0] // 10 + 1)
                        )
                    # Decade buckets bound index size even for very broad intervals.
                    keys.update(
                        (fact.predicate, str(y)) for y in range(p[0][0] // 10, p[1][0] // 10 + 1)
                    )
            elif fact.value.value and (key := _key(fact.value.value)) and _informative(key):
                keys.add((fact.predicate, key))
                if fact.predicate in {
                    "father",
                    "mother",
                    "parent",
                    "spouse",
                    "child",
                    "sibling",
                    "relative",
                }:
                    keys.update(("relative_token", t) for t in key.split() if _informative(t))
                if fact.predicate in {
                    "birth_place",
                    "residence",
                    "residence_place",
                    "death_place",
                    "location",
                }:
                    for a, b in self.score_config.location_aliases:
                        ak, bk = _key(a), _key(b)
                        if key in {ak, bk}:
                            keys.add((fact.predicate, bk if key == ak else ak))
        if keys:
            keys.update(("source", r.source_id) for r in record.record.mention.source_refs)
            keys.update(("document", r.document_id) for r in record.record.mention.source_refs)
        return keys

    def candidates(self, query, config):
        if query.dictionary_version != self.normalizer.dictionary.version:
            raise ValueError("Query dictionary differs from index normalizer")
        keys = self.blocking_keys(query)
        if not keys:
            if config.empty_query == "error":
                raise ValueError("Empty or uninformative query")
            return CandidateBatch(records=(), pool_size=0, postings_visited=0, truncated=False)
        votes, visited = Counter(), 0
        family_votes = defaultdict(dict)
        for key in sorted(keys):
            posting = self._index.get(key, ())
            visited += len(posting)
            weight = (1 if key[0] == "gram" else 4) / max(1, len(posting))
            for mid in sorted(posting):
                if mid != query.record.mention.id:
                    # Correlated trigrams/variants cannot overwhelm a rare date,
                    # place or relative. Each blocking family casts one best vote.
                    family = key[0]
                    family_votes[mid][family] = max(family_votes[mid].get(family, 0), weight)
        votes.update({mid: sum(families.values()) for mid, families in family_votes.items()})
        truncated = len(votes) > config.max_candidates
        if truncated and config.ambiguous_query == "error":
            raise ValueError("Ambiguous query exceeds candidate budget")
        ids = sorted(votes, key=lambda mid: (-votes[mid], mid))[: config.max_candidates]
        if truncated and config.ambiguous_query == "empty":
            ids = []
        return CandidateBatch(
            records=tuple(self._records[mid] for mid in ids),
            pool_size=len(votes),
            postings_visited=visited,
            truncated=truncated,
        )


class SearchResult(Model):
    source_id: str
    candidates: tuple[CandidateMatch, ...]
    checked_candidates: int
    pool_size: int
    postings_visited: int
    truncated: bool
    search_config: SearchConfig
    algorithm_version: str = "c-01.3-2+" + ALGORITHM_VERSION
    score_config_version: str
    score_config_sha256: str
    status: Literal["proposed"] = "proposed"


class MatchingEngine:
    def __init__(
        self,
        source: CandidateSource,
        *,
        score_config: ScoreConfig | None = None,
        normalizer: RussianNameNormalizer | None = None,
    ):
        self.source = source
        self.score_config = score_config or ScoreConfig()
        self.normalizer = normalizer or RussianNameNormalizer()
        if isinstance(source, CollectionCandidateSource) and (
            source.score_config != self.score_config
            or source.normalizer.dictionary != self.normalizer.dictionary
        ):
            raise ValueError("Index and engine must use the same configuration and dictionary")

    def search(self, query: PreparedRecord, config: SearchConfig | None = None):
        cfg = config or SearchConfig()
        batch = self.source.candidates(query, cfg)
        # Enforce the budget even for externally implemented sources.
        records = batch.records[: cfg.max_candidates]
        matches = [
            compare_records(query, r, config=self.score_config, normalizer=self.normalizer)
            for r in records
            if r.record.mention.id != query.record.mention.id
        ]
        matches = [m for m in matches if m.score >= cfg.min_score]
        matches.sort(
            key=(lambda m: (-m.score, m.candidate_id))
            if cfg.order == "score_desc_id_asc"
            else (lambda m: m.candidate_id)
        )
        return SearchResult(
            source_id=query.record.mention.id,
            candidates=tuple(matches[: cfg.max_results]),
            checked_candidates=len(records),
            pool_size=batch.pool_size,
            postings_visited=batch.postings_visited,
            truncated=batch.truncated or len(batch.records) > len(records),
            search_config=cfg,
            score_config_version=self.score_config.version,
            score_config_sha256=self.score_config.fingerprint,
        )
