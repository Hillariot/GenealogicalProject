"""Preserved source spellings and explained search hypotheses; never identity resolution."""

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache
from itertools import islice, product
from typing import Literal, Protocol

from pydantic import Field, model_validator
from rapidfuzz import process
from rapidfuzz.distance import OSA

from .models import Model, NameParts, Text

MatchKind = Literal[
    "exact",
    "orthographic",
    "dictionary",
    "abbreviation",
    "tentative",
    "fuzzy",
    "different",
    "insufficient",
]
VariantKind = Literal["known_variant", "abbreviation", "tentative"]
HISTORICAL = str.maketrans({"ѣ": "е", "і": "и", "ѳ": "ф"})
CONFUSABLES = str.maketrans(
    {
        "a": "а",
        "c": "с",
        "e": "е",
        "o": "о",
        "p": "р",
        "x": "х",
        "y": "у",
        "k": "к",
        "m": "м",
        "t": "т",
        "h": "н",
        "b": "в",
        "0": "о",
    }
)
CONSONANTS = "бвгджзйклмнпрстфхцчшщ"
MAX_NAME_LENGTH = 512
NORMALIZER_VERSION = "ru-search-0.4"
MAX_VARIANTS = 32


class Transformation(Model):
    rule: str
    before: str
    after: str


class SearchVariant(Model):
    value: str
    kind: Literal[
        "orthographic",
        "known_variant",
        "abbreviation",
        "tentative",
        "ocr",
        "morphological",
        "fuzzy",
    ]
    explanation: str
    source: str | None = None
    score: float | None = Field(default=None, ge=0, le=1)


class NormalizedName(Model):
    original: str | None
    key: str | None
    transformations: tuple[Transformation, ...] = ()
    variants: tuple[SearchVariant, ...] = ()
    # Components are explicit: an unlabelled sequence is not silently parsed as S-I-P.
    parts: NameParts = Field(default_factory=NameParts)
    # Old persisted projections remain readable and can be explicitly reindexed.
    normalizer_version: str = "ru-search-0.1"


def normalize_text(value: str | None) -> NormalizedName:
    if value is None:
        return NormalizedName(original=None, key=None)
    if len(value) > MAX_NAME_LENGTH:
        raise ValueError(f"A name is limited to {MAX_NAME_LENGTH} characters")
    original = value
    changes = []

    def apply(rule, after):
        nonlocal value
        if value != after:
            changes.append(Transformation(rule=rule, before=value, after=after))
            value = after

    apply("unicode_nfkc", unicodedata.normalize("NFKC", value))
    apply("casefold", value.casefold())
    apply("historical_letters_ѣ_і_ѳ", value.translate(HISTORICAL))
    apply("yo_search_fold", value.replace("ё", "е"))
    # Hyphens remain boundaries inside compound surnames; damage marks remain visible.
    cleaned = []
    for char in value:
        if char in "‐‑‒–—−":
            cleaned.append("-")
        elif char in "?_�":
            cleaned.append(char)
        elif unicodedata.category(char).startswith("P") or char in "/\\|":
            cleaned.append(" " if char != "-" else "-")
        elif unicodedata.category(char) == "Cf":
            cleaned.append(" ")
        else:
            cleaned.append(char)
    apply("punctuation_and_separators", "".join(cleaned))
    apply("spaces_and_line_breaks", " ".join(value.split()))
    apply(
        "terminal_hard_sign_after_consonant", re.sub(rf"([{CONSONANTS}])ъ(?=$|[\s-])", r"\1", value)
    )
    return NormalizedName(original=original, key=value or None, transformations=tuple(changes))


class VariantEntry(Model):
    left: Text
    right: Text
    kind: VariantKind
    reason: Text
    source: str | None = None
    left_forms: tuple[str, ...] = ()
    right_forms: tuple[str, ...] = ()

    @model_validator(mode="after")
    def normalized(self):
        if (
            normalize_text(self.left).key != self.left
            or normalize_text(self.right).key != self.right
        ):
            raise ValueError("Dictionary entries must be normalized search keys")
        if self.left == self.right or " " in self.left or " " in self.right:
            raise ValueError("Dictionary links distinct single given names only")
        for form in (*self.left_forms, *self.right_forms):
            if not form or " " in form or normalize_text(form).key != form:
                raise ValueError("Dictionary forms must be normalized single given names")
        return self


class VariantDictionary(Model):
    version: Text
    entries: tuple[VariantEntry, ...] = ()

    @model_validator(mode="after")
    def unique(self):
        pairs = [frozenset((e.left, e.right)) for e in self.entries]
        if len(set(pairs)) != len(pairs):
            raise ValueError("Duplicate or conflicting dictionary link")
        return self

    def links(self, key: str) -> Iterable[tuple[str, VariantEntry]]:
        # Direct links only: no transitive equivalence classes.
        for entry in self.entries:
            if entry.left == key:
                yield entry.right, entry
            elif entry.right == key:
                yield entry.left, entry


DEFAULT_DICTIONARY = VariantDictionary(
    version="ru-given-names-0.2",
    entries=(
        VariantEntry(
            left="иоанн",
            right="иван",
            kind="known_variant",
            reason="Traditional church/secular given-name pair; not evidence of identity",
            source="https://lexicography.online/onomastics/petrovsky/и/иван",
            left_forms=("иоанна", "иоанну", "иоанном", "иоанне"),
            right_forms=("ивана", "ивану", "иваном", "иване"),
        ),
        VariantEntry(
            left="феодор",
            right="федор",
            kind="known_variant",
            reason="Traditional church/secular given-name pair; not evidence of identity",
            source="https://lexicography.online/onomastics/petrovsky/ф/фёдор",
            left_forms=("феодора", "феодору", "феодором", "феодоре"),
            right_forms=("федора", "федору", "федором", "федоре"),
        ),
        VariantEntry(
            left="михаил",
            right="мих",
            kind="abbreviation",
            reason="Explicit given-name abbreviation; requires corroborating facts",
        ),
        VariantEntry(
            left="николай",
            right="никол",
            kind="abbreviation",
            reason="Explicit given-name abbreviation; requires corroborating facts",
        ),
        VariantEntry(
            left="александр",
            right="алекс",
            kind="tentative",
            reason="Abbreviation may also denote Алексей; search hypothesis only",
        ),
        VariantEntry(
            left="алексей",
            right="алекс",
            kind="tentative",
            reason="Abbreviation may also denote Александр; search hypothesis only",
        ),
        VariantEntry(
            left="александр",
            right="саша",
            kind="tentative",
            reason="Short form is ambiguous, including Александра",
        ),
        VariantEntry(
            left="александра",
            right="саша",
            kind="tentative",
            reason="Short form is ambiguous, including Александр",
        ),
    ),
)


def _ocr_key(key: str) -> str:
    def token(match):
        text = match[0]
        # Do not transliterate an entirely Latin word or reinterpret a pure number.
        return text.translate(CONFUSABLES) if re.search(r"[а-яѣіѳѵ]", text) else text

    return re.sub(r"[\w]+", token, key)


def _informative(key: str | None) -> bool:
    return bool(key and any(len(re.sub(r"[^а-яѣіѳѵa-z]", "", t)) >= 2 for t in key.split()))


class ComponentComparison(Model):
    kind: MatchKind
    score: float | None = Field(default=None, ge=0, le=1)
    left: NormalizedName
    right: NormalizedName
    explanations: tuple[str, ...] = ()


class NameComparison(Model):
    full: ComponentComparison
    surname: ComponentComparison
    given_name: ComponentComparison
    patronymic: ComponentComparison
    dictionary_version: str
    identity_status: Literal["unassessed"] = "unassessed"


class NameNormalizer(Protocol):
    def normalize(
        self, original: str | None, *, parts: NameParts | None = None
    ) -> NormalizedName: ...

    def compare(
        self,
        left: str | None,
        right: str | None,
        *,
        left_parts: NameParts | None = None,
        right_parts: NameParts | None = None,
    ) -> NameComparison: ...


def _distance(a: str, b: str) -> int:
    """Preserve the existing comparison metric using RapidFuzz's implementation."""
    return OSA.distance(a, b)


@lru_cache(maxsize=1)
def _morphology():
    # Import and dictionary loading are lazy; no model download or extraction dependency.
    from pymorphy3 import MorphAnalyzer

    return MorphAnalyzer()


@lru_cache(maxsize=8192)
def _personal_forms(token, component):
    if not re.fullmatch(r"[а-я]+(?:-[а-я]+)*", token):
        return ()
    required = {"given_name": {"Name"}, "patronymic": {"Patr"}, "surname": {"Surn"}}.get(
        component, {"Name", "Patr", "Surn"}
    )
    parses = _morphology().parse(token)
    known = [p for p in parses if p.is_known and "sing" in p.tag]
    # In unlabelled input a common noun is not silently declared a person's name.
    if component == "full" and any(
        not p.tag.grammemes & required and not {"ADJF", "Poss"} <= p.tag.grammemes for p in known
    ):
        return ()
    forms = set()
    for parsed in known:
        if not parsed.tag.grammemes & required:
            continue
        nominative = parsed.inflect({"nomn", "sing"})
        if nominative:
            forms.add(normalize_text(nominative.word).key)
    return tuple(sorted(forms))


@lru_cache(maxsize=8192)
def _personal_inflections(token, component):
    """Finite dictionary forms for indexed query expansion; no suffix guessing."""
    if not _personal_forms(token, component):
        return ()
    required = {"given_name": {"Name"}, "patronymic": {"Patr"}, "surname": {"Surn"}}.get(
        component, {"Name", "Patr", "Surn"}
    )
    return tuple(
        sorted(
            {
                normalize_text(form.word).key
                for parsed in _morphology().parse(token)
                if parsed.is_known and "sing" in parsed.tag and parsed.tag.grammemes & required
                for form in parsed.lexeme
                if "sing" in form.tag
            }
        )
    )


class RussianNameNormalizer:
    def __init__(
        self, dictionary: VariantDictionary = DEFAULT_DICTIONARY, *, fuzzy_threshold: float = 0.75
    ):
        if not 0 < fuzzy_threshold <= 1:
            raise ValueError("Fuzzy threshold must be in (0, 1]")
        self.dictionary = dictionary
        self.fuzzy_threshold = fuzzy_threshold

    def _token_variants(self, token, component):
        variants = []
        lemmas = set(_personal_forms(token, component))
        for lemma in sorted(lemmas - {token}):
            variants.append(
                SearchVariant(
                    value=lemma,
                    kind="morphological",
                    explanation="pymorphy3 singular nominative hypothesis; case/gender ambiguity is retained",
                    source="pymorphy3:2.0.6/OpenCorpora",
                )
            )
        if component in {"given_name", "full"}:
            # Only reviewed forms of the given name itself; never derive a child's patronymic.
            for entry in self.dictionary.entries:
                for head, forms in (
                    (entry.left, entry.left_forms),
                    (entry.right, entry.right_forms),
                ):
                    if token in forms:
                        lemmas.add(head)
                        variants.append(
                            SearchVariant(
                                value=head,
                                kind="tentative",
                                source=entry.source,
                                explanation="Reviewed given-name case reading; another name/gender may fit: "
                                + entry.reason,
                            )
                        )
            for lemma in sorted({token, *lemmas}):
                # In a full string the given-name role is only a hypothesis.
                reviewed_head = any(
                    e.source and lemma in {e.left, e.right} for e in self.dictionary.entries
                )
                if component == "full" and not (
                    reviewed_head or _personal_forms(lemma, "given_name")
                ):
                    continue
                for value, entry in self.dictionary.links(lemma):
                    variants.append(
                        SearchVariant(
                            value=value,
                            kind=entry.kind
                            if component == "given_name" and lemma == token
                            else "tentative",
                            explanation=entry.reason
                            + "; inferred component/case readings are search hypotheses only",
                            source=entry.source,
                        )
                    )
        if "ѵ" in token:
            for letter in ("и", "в"):
                candidate = token.replace("ѵ", letter)
                roles = (
                    ("given_name", "surname", "patronymic") if component == "full" else (component,)
                )
                if any(_personal_forms(candidate, role) for role in roles):
                    variants.append(
                        SearchVariant(
                            value=candidate,
                            kind="tentative",
                            explanation="Izhitsa reading hypothesis supported by a personal-name dictionary analysis; original retained",
                        )
                    )
        return variants

    def _linguistic_variants(self, key, component, parts):
        tokens = key.split()
        if component != "full" and len(tokens) != 1:
            return []
        choices = []
        for token in tokens:
            unchanged = SearchVariant(
                value=token, kind="orthographic", explanation="Source search spelling"
            )
            options = [unchanged]
            seen = {token}
            roles = [
                role
                for role in ("surname", "given_name", "patronymic")
                if parts and normalize_text(getattr(parts, role)).key == token
            ]
            token_component = roles[0] if component == "full" and len(roles) == 1 else component
            for variant in self._token_variants(token, token_component):
                if variant.value not in seen:
                    seen.add(variant.value)
                    options.append(variant)
            choices.append(options)
        variants = []
        for combination in islice(product(*choices), MAX_VARIANTS):
            changed = [v for v, token in zip(combination, tokens, strict=True) if v.value != token]
            if not changed:
                continue
            variants.append(
                SearchVariant(
                    value=" ".join(v.value for v in combination),
                    kind="tentative"
                    if any(v.kind == "tentative" for v in changed)
                    else changed[0].kind,
                    explanation="; ".join(dict.fromkeys(v.explanation for v in changed)),
                    source="; ".join(dict.fromkeys(v.source for v in changed if v.source)) or None,
                )
            )
        return variants

    def normalize(
        self,
        original: str | None,
        *,
        parts: NameParts | None = None,
        component: Literal["full", "surname", "given_name", "patronymic"] = "full",
    ) -> NormalizedName:
        normalized = normalize_text(original)
        variants = []
        if normalized.key:
            variants.append(
                SearchVariant(
                    value=normalized.key,
                    kind="orthographic",
                    explanation="Deterministic search spelling; original preserved",
                )
            )
            ocr = _ocr_key(normalized.key)
            if ocr != normalized.key:
                variants.append(
                    SearchVariant(
                        value=ocr,
                        kind="ocr",
                        explanation="Hypothesis: Cyrillic/Latin/digit glyph confusion; not an orthographic equivalence",
                    )
                )
            # Ambiguous OCR glyphs remain distinct proposals, including both readings of 1.
            if "1" in ocr and re.search(r"[а-я]", ocr):
                for letter in ("и", "л"):
                    reading = re.sub(
                        r"\w+",
                        lambda m, letter=letter: (
                            m[0].replace("1", letter) if re.search(r"[а-яѵ]", m[0]) else m[0]
                        ),
                        ocr,
                    )
                    if reading != ocr:
                        variants.append(
                            SearchVariant(
                                value=reading,
                                kind="ocr",
                                explanation="Hypothesis: OCR digit 1 may represent и or л; requires source review",
                            )
                        )
            variants.extend(self._linguistic_variants(normalized.key, component, parts))
        unique = {}
        for variant in variants:
            unique.setdefault(variant.value, variant)
        return NormalizedName(
            **normalized.model_dump(exclude={"parts", "variants", "normalizer_version"}),
            parts=parts or NameParts(),
            variants=tuple(islice(unique.values(), MAX_VARIANTS)),
            normalizer_version=NORMALIZER_VERSION,
        )

    def suggest_variants(
        self, original: str | None, candidates: Iterable[str], *, limit: int = 5
    ) -> tuple[SearchVariant, ...]:
        """Bounded fuzzy hypotheses from an explicitly supplied vocabulary, never corrections."""
        if not 1 <= limit <= MAX_VARIANTS:
            raise ValueError(f"Suggestion limit must be in [1, {MAX_VARIANTS}]")
        normalized = normalize_text(original)
        if not _informative(normalized.key) or len(normalized.key) < 3:
            return ()
        query = _ocr_key(normalized.key)
        keys = sorted(
            {
                key
                for candidate in candidates
                if (key := normalize_text(candidate).key)
                and len(key) >= 3
                and key != normalized.key
            }
        )
        return tuple(
            SearchVariant(
                value=value,
                kind="fuzzy",
                score=min(score, 0.95),
                explanation="RapidFuzz OSA similarity to supplied vocabulary; uncalibrated search proposal, not identity evidence",
                source="RapidFuzz:OSA.normalized_similarity",
            )
            for value, score, _ in process.extract(
                query,
                keys,
                scorer=OSA.normalized_similarity,
                score_cutoff=self.fuzzy_threshold,
                limit=limit,
            )
            if value != normalized.key
        )

    def search_variants(
        self,
        original: str | None,
        *,
        component: Literal["full", "surname", "given_name", "patronymic"] = "full",
    ) -> tuple[SearchVariant, ...]:
        return self.normalize(original, component=component).variants

    def _compare(
        self,
        left: str | None,
        right: str | None,
        component: Literal["full", "surname", "given_name", "patronymic"],
        *,
        left_parts: NameParts | None = None,
        right_parts: NameParts | None = None,
    ) -> ComponentComparison:
        a = self.normalize(left, component=component, parts=left_parts)
        b = self.normalize(right, component=component, parts=right_parts)

        def result(kind, score=None, *reasons):
            return ComponentComparison(
                kind=kind, score=score, left=a, right=b, explanations=reasons
            )

        if not _informative(a.key) or not _informative(b.key):
            return result("insufficient", None, "Missing, damaged-only or initial-only input")
        damage = any(c in (a.key + b.key) for c in "?_�")
        if a.key == b.key and not damage:
            return result(
                "exact" if left == right else "orthographic",
                1.0,
                "Equality of spelling is not equality of people",
            )
        if component == "full" and not damage:
            aa, bb = a.key.split(), b.key.split()
            if (
                len(aa) == len(bb) >= 2
                and any(re.search(r"(?<![А-ЯЁа-яё])[А-ЯЁ]\.", raw or "") for raw in (left, right))
                and any(x == y and len(x) >= 2 for x, y in zip(aa, bb, strict=True))
                and all(
                    x == y or len(x) == 1 and y.startswith(x) or len(y) == 1 and x.startswith(y)
                    for x, y in zip(aa, bb, strict=True)
                )
            ):
                return result("abbreviation", None, "Aligned initials are not identity evidence")
        if component == "full" and (
            set(a.key.split()) < set(b.key.split()) or set(b.key.split()) < set(a.key.split())
        ):
            return result(
                "insufficient",
                None,
                "One source supplies only a subset of the full-name tokens; missing parts are not a contradiction",
            )
        if component == "given_name":
            for value, entry in self.dictionary.links(a.key):
                if value == b.key:
                    return result(
                        {
                            "known_variant": "dictionary",
                            "abbreviation": "abbreviation",
                            "tentative": "tentative",
                        }[entry.kind],
                        None,
                        entry.reason,
                    )
        # Only a direct reading of one source spelling as the other is accepted.
        # Shared tentative variants (e.g. two names linked to Саша) are not equality.
        if not damage:
            readings = [
                v
                for source, target in ((a, b), (b, a))
                for v in source.variants
                if v.value == target.key and v.kind in {"morphological", "tentative"}
            ]
            # Two different cases may share a dictionary nominative without
            # sharing a tentative nickname. Keep this linguistic reading uncertain.
            shared_forms = {v.value for v in a.variants if v.kind == "morphological"} & {
                v.value for v in b.variants if v.kind == "morphological"
            }
            if readings or shared_forms:
                return result(
                    "tentative",
                    None,
                    "Direct case or historical reading; ambiguity retained",
                    *(v.explanation for v in readings),
                    *(
                        "Shared dictionary nominative hypothesis: " + form
                        for form in sorted(shared_forms)
                    ),
                )
        aa, bb = _ocr_key(a.key), _ocr_key(b.key)
        if aa == bb and not damage:
            return result(
                "fuzzy",
                0.95,
                "Equality only after a hypothetical OCR glyph substitution",
                "Score is a string heuristic, not an identity probability",
            )
        score = 1 - _distance(aa, bb) / max(len(aa), len(bb))
        # Damaged identical strings are not promoted to certain orthographic evidence.
        if min(len(aa), len(bb)) >= 3 and score >= self.fuzzy_threshold:
            return result(
                "fuzzy",
                min(score, 0.95) if damage else score,
                "Normalized edit/transposition similarity; uncalibrated",
                "No morphological or identity inference",
            )
        return result(
            "different", score, "No supported spelling or direct dictionary correspondence"
        )

    def compare(
        self,
        left: str | None,
        right: str | None,
        *,
        left_parts: NameParts | None = None,
        right_parts: NameParts | None = None,
    ) -> NameComparison:
        lp, rp = left_parts or NameParts(), right_parts or NameParts()
        return NameComparison(
            full=self._compare(left, right, "full", left_parts=lp, right_parts=rp),
            surname=self._compare(lp.surname, rp.surname, "surname"),
            given_name=self._compare(lp.given_name, rp.given_name, "given_name"),
            patronymic=self._compare(lp.patronymic, rp.patronymic, "patronymic"),
            dictionary_version=self.dictionary.version,
        )


def normalize_name(original: str | None, *, parts: NameParts | None = None) -> NormalizedName:
    return RussianNameNormalizer().normalize(original, parts=parts)


def search_variants(
    original: str | None,
    *,
    component: Literal["full", "surname", "given_name", "patronymic"] = "full",
) -> tuple[SearchVariant, ...]:
    return RussianNameNormalizer().search_variants(original, component=component)


def compare_names(
    left: str | None,
    right: str | None,
    *,
    left_parts: NameParts | None = None,
    right_parts: NameParts | None = None,
) -> NameComparison:
    return RussianNameNormalizer().compare(
        left, right, left_parts=left_parts, right_parts=right_parts
    )
