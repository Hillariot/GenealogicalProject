"""Source-derived values shared by the Qwen verifier and the control set."""

import re
from calendar import monthrange
from collections.abc import Iterator
from functools import lru_cache
from itertools import product
from unicodedata import normalize

from genealogy_extraction.core import MONTHS, Uncertain
from genealogy_extraction.source_text import historical_shadow
from genealogy_extraction.source_values import ATOM, UNKNOWN

NAME_WORD = r"[^\W\d_]+(?:[-‐][^\W\d_]+)*"
NAME_COMPONENT = rf"(?:[А-ЯЁѢІѲѴA-Z]\.|{NAME_WORD})"
NAME_TOKEN = re.compile(NAME_COMPONENT)
APPROX = re.compile(r"^(?:около|ок\.|приблизительно)\s+")
YEAR_UNIT = r"г(?:од(?:ами|а|у)?|\.)?"
YEAR_SUFFIX = re.compile(rf"\s+{YEAR_UNIT}$")
MONTH_NUMBER = {**{name[:3]: number for name, number in MONTHS.items()}, "май": "05", "мае": "05"}
DMY = re.compile(r"(\d{1,2})[./](\d{1,2})[./](\d{4})")
ISO = re.compile(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?")
WORD_DATE = re.compile(r"(?:(\d{1,2})(?:-го)?\s+)?([а-я]+)(?:\s+(\d{4}))?")
DAY_WITHOUT_MONTH = re.compile(r"\d{1,2}-го\s+\d{4}")
RANGE = re.compile(r"между\s+(.+)\s+и\s+(.+)|с\s+(.+)\s+по\s+(.+)|(.+?)\s*[–—]\s*(.+)")
AGE = re.compile(
    r"(?<![\w\d])(?:около\s+|ок\.\s+|приблизительно\s+)?"
    r"\d{1,3}(?:\s*[–—-]\s*\d{1,3})?\s+(?:лет|год(?:а|ов)?|месяц(?:а|ев)?|день|дня|дней)\b"
)
EXPLICIT_UNKNOWN = r"неизвест\w*|не\s+(?:указан\w*|установлен\w*)|неразборчиво"
DATE_ATOM = rf"(?:\d{{4}}-\d{{2}}(?:-\d{{2}})?|\d{{1,2}}-го\s+\d{{4}}|{ATOM})"
DATED = rf"{DATE_ATOM}(?:\s+{YEAR_UNIT})?"
DATE_EVIDENCE = re.compile(
    rf"(?<![\w?])(?:(?:около|ок\.|приблизительно|не ранее|не позднее)\s+)?"
    rf"(?:между\s+{DATED}\s+и\s+{DATED}|с\s+{DATED}\s+по\s+{DATED}"
    rf"|{DATED}(?:\s*[–—-]\s*{DATED})?)(?![\w?])|\b(?:{EXPLICIT_UNKNOWN})\b",
    re.I,
)
AGE_EVIDENCE = re.compile(AGE.pattern + r"|\b(?:" + EXPLICIT_UNKNOWN + r")\b", re.I)


def source_view(text):
    return historical_shadow(normalize("NFC", text))[0].casefold().replace("ё", "е")


def normalized_name(text):
    value = historical_shadow(normalize("NFC", text))[0]
    # A Latin I immediately before Cyrillic is an archival transcription variant.
    return " ".join(re.sub(r"\bI(?=[а-яё])", "И", value, flags=re.I).split())


@lru_cache(maxsize=1)
def _russian_morphology():
    from pymorphy3 import MorphAnalyzer

    return MorphAnalyzer()


def display_name(text):
    """Choose one dictionary-backed reading with matching case, gender and name roles."""
    fallback = normalized_name(text)
    words = fallback.split()
    if len(words) not in {2, 3} or not all(
        re.fullmatch(r"[А-ЯЁ][а-яё]{1,}", word) for word in words
    ):
        return fallback
    try:
        analyzer = _russian_morphology()
    except ImportError as exc:
        raise ValueError("Inflected-name normalization requires the morphology extra") from exc
    readings = []
    for word in words:
        readings.append(
            {
                (role, parsed.tag.case, parsed.tag.gender, nominative.word.capitalize())
                for parsed in analyzer.parse(word)
                if parsed.is_known and parsed.tag.number == "sing" and parsed.tag.gender
                for role in ("Name", "Patr", "Surn")
                if role in parsed.tag
                if (nominative := parsed.inflect({"nomn", "sing", parsed.tag.gender}))
                and nominative.tag.gender == parsed.tag.gender
            }
        )
    # One first name, one surname and, when present, one patronymic. Keep the
    # source's ordering and never use this display field for occurrence lookup.
    roles = {"Name", "Surn"} | ({"Patr"} if len(words) == 3 else set())
    options = {
        " ".join(form for _, _, _, form in reading)
        for reading in product(*readings)
        if {role for role, _, _, _ in reading} == roles
        and len({case for _, case, _, _ in reading}) == 1
        and len({gender for _, _, gender, _ in reading}) == 1
    }
    return next(iter(options)) if len(options) == 1 else fallback


def name_key(text):
    return normalized_name(text).casefold().replace("ё", "е").replace("‐", "-")


def name_spans(quote, name) -> Iterator[tuple[int, int]]:
    def joined(text, tokens):
        return bool(tokens) and all(
            text[a.end() : b.start()].isspace()
            or (a.group().endswith(".") and a.end() == b.start())
            for a, b in zip(tokens, tokens[1:], strict=False)
        )

    target_tokens = list(NAME_TOKEN.finditer(name.strip()))
    if (
        not joined(name.strip(), target_tokens)
        or target_tokens[0].start() != 0
        or target_tokens[-1].end() != len(name.strip())
    ):
        return
    target = [name_key(token.group()) for token in target_tokens]
    tokens = list(NAME_TOKEN.finditer(quote))
    keys = [name_key(token.group()) for token in tokens]
    for i in range(len(tokens) - len(target) + 1):
        if keys[i : i + len(target)] != target:
            continue
        start, end = tokens[i].start(), tokens[i + len(target) - 1].end()
        if joined(quote, tokens[i : i + len(target)]):
            yield start, end


def inflected_spans(quote, name):
    """Match an entire nominative proposal to one grammatical form in its exact quote."""
    words = name.split()
    if len(words) not in {2, 3} or not all(re.fullmatch(r"[А-ЯЁ][а-яё]+", w) for w in words):
        return
    tokens = list(NAME_TOKEN.finditer(quote))
    for index in range(len(tokens) - len(words) + 1):
        start, end = tokens[index].start(), tokens[index + len(words) - 1].end()
        raw = quote[start:end]
        if name_key(display_name(raw)) == name_key(name):
            yield start, end


def _numeric_date(year, month=None, day=None):
    if int(year) < 1 or (month is not None and not 1 <= int(month) <= 12):
        return None
    if day is not None:
        # Preserve dates under either calendar without converting a date of unknown style.
        calendar_year = 2000 if int(year) % 4 == 0 else 2001
        if not 1 <= int(day) <= monthrange(calendar_year, int(month))[1]:
            return None
    return "-".join(
        f"{int(part):02d}" if i else f"{int(part):04d}"
        for i, part in enumerate((year, month, day))
        if part is not None
    )


def _date_atom(value):
    if match := ISO.fullmatch(value):
        return _numeric_date(*match.groups())
    if match := DMY.fullmatch(value):
        return _numeric_date(match[3], match[2], match[1])
    if (match := WORD_DATE.fullmatch(value)) and (month := MONTH_NUMBER.get(match[2][:3])):
        if match[3]:
            return _numeric_date(match[3], month, match[1])
        if match[1] and not 1 <= int(match[1]) <= monthrange(2000, int(month))[1]:
            return None
        return value  # The source did not give a year.
    return None


def temporal_value(raw, *, age=False):
    text = source_view(raw).strip()
    if UNKNOWN.fullmatch(text) or (
        not age and ("?" in text or text.startswith(("не ранее", "не позднее")))
    ):
        return Uncertain(value=None, precision="unknown", original=raw)
    approximate = bool(APPROX.match(text))
    text = APPROX.sub("", text)
    if age:
        match = re.fullmatch(r"(\d{1,3})(?:\s*[–—-]\s*(\d{1,3}))?\s+([а-я]+)", text)
        if not match or not AGE.fullmatch(text):
            return None
        if match[2]:
            if int(match[1]) > int(match[2]):
                return None
            earliest, latest = (f"{match[i]} {match[3]}" for i in (1, 2))
            return Uncertain(
                value=None, precision="range", earliest=earliest, latest=latest, original=raw
            )
        value = f"{match[1]} {match[3]}"
    else:
        text = YEAR_SUFFIX.sub("", text)
        if DAY_WITHOUT_MONTH.fullmatch(text):
            return Uncertain(value=None, precision="unknown", original=raw)
        bounds = RANGE.fullmatch(text) or re.fullmatch(r"(\d{4})\s*-\s*(\d{4})", text)
        if bounds:
            low, high = (
                _date_atom(YEAR_SUFFIX.sub("", part.strip()))
                for part in bounds.groups()
                if part is not None
            )
            # Only explicit ordered, comparable bounds can certify a closed interval.
            if (
                not low
                or not high
                or not ISO.fullmatch(low)
                or not ISO.fullmatch(high)
                or low > high
            ):
                return None
            return Uncertain(value=None, precision="range", earliest=low, latest=high, original=raw)
        value = _date_atom(text)
        if value is None:
            return None
    return Uncertain(value=value, precision="approximate" if approximate else "exact", original=raw)


def temporal_matches(actual, proposed, *, age=False):
    if source_view(actual.original).strip() == source_view(proposed).strip():
        return True
    value = temporal_value(proposed, age=age)
    if value is None:
        return False
    if actual.value is not None:
        return actual.value == value.value and not (
            actual.precision == "exact" and value.precision != "exact"
        )
    return (
        actual.precision == "range"
        and value.precision == "range"
        and (actual.earliest, actual.latest) == (value.earliest, value.latest)
    )


def temporal_evidence(text, *, age=False):
    """Yield maximal source expressions and positions in the original text."""
    shadow, offsets = historical_shadow(text)
    pattern = AGE_EVIDENCE if age else DATE_EVIDENCE
    for match in pattern.finditer(shadow.replace("ё", "е").replace("Ё", "Е")):
        start, end = offsets[match.start()][0], offsets[match.end() - 1][1]
        if value := temporal_value(text[start:end], age=age):
            yield start, end, value
