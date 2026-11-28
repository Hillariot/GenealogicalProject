"""Compare only source-backed evidence already available in a candidate pair."""

import re
from dataclasses import dataclass

from pydantic import ValidationError

from genealogy_extraction.core import Uncertain
from genealogy_extraction.evidence_values import (
    name_key,
    name_spans,
    source_view,
    temporal_evidence,
)
from genealogy_extraction.qwen_evidence import DATE_CUES, LINK, NEGATED, ROLE_WORDS

VITAL = {"birth_date", "death_date"}
EVENT = VITAL | {"baptism_date", "marriage_date", "document_date"}
FAMILY = {"father", "mother", "parent", "spouse", "child"}
PLACE = {
    "residence",
    "birth_place",
    "origin_place",
    "death_place",
    "marriage_place",
    "baptism_place",
}
YEAR = re.compile(r"(\d{4})(?:-\d{2}(?:-\d{2})?)?")
AGE_YEARS = re.compile(r"(\d{1,3}) (?:лет|год(?:а|ов)?)")
REASONS = {
    "name": "Совместимое написание имени в двух источниках.",
    "vital": "Совпадает явно указанная полная дата одного события.",
    "family": "Совпадает полное имя участника с явно указанной семейной ролью.",
    "time": "Согласуются год события и приблизительный интервал рождения по возрасту.",
    "place": "Совпадает указанное место. Это сопутствующее свидетельство.",
    "date_conflict": "Явно указанные годы или интервалы одного события не пересекаются.",
    "life_conflict": "Подтверждённое событие произошло позже указанного года смерти.",
    "parent_conflict": "В источниках названы разные родители в одной роли.",
    "spouse_review": "Названы разные супруги. Возможны повторный брак и неполнота сведений.",
    "age_review": "Указанные возрасты и годы событий расходятся. Возраст мог быть округлён.",
    "date_review": "Годы расходятся, но хотя бы один источник даёт неточное значение.",
    "child_review": "Названы разные дети. Возможны несколько детей и неполнота сведений.",
}


@dataclass(frozen=True)
class Item:
    id: str
    predicate: str
    value: Uncertain
    refs: list

    @property
    def key(self):
        return name_key(self.value.value or "")


def _source(ref):
    return tuple(ref.get(key) for key in ("source_id", "document_id", "page_id"))


def _evidence(side):
    seed = side["evidence"].get(side.get("mention_id"), {})
    names = seed.get("source_refs", ())
    seed_value = seed.get("value", {}).get("original") or seed.get("value", {}).get("value")
    if not seed_value or not any(list(name_spans(ref["quote"], seed_value)) for ref in names):
        return []
    sources = {_source(ref) for ref in names}
    verified = []
    for key, item in side["evidence"].items():
        predicate = item.get("predicate")
        if predicate not in {"name", "age"} | EVENT | FAMILY | PLACE:
            continue
        try:
            value = Uncertain.model_validate(item.get("value"))
        except ValidationError:
            continue
        for ref in item.get("source_refs", []):
            quote = ref["quote"]
            if _source(ref) not in sources or NEGATED.search(source_view(quote)):
                continue
            if _grounded(predicate, value, quote, seed_value):
                verified.append(Item(key, predicate, value, item["source_refs"]))
                break
    return verified


def _grounded(predicate, value, quote, name):
    if predicate == "name":
        return bool(value.value and list(name_spans(quote, value.value)))
    if predicate in EVENT or predicate == "age":
        if not list(name_spans(quote, name)):
            return False
        witnesses = [
            evidence for _, _, evidence in temporal_evidence(quote, age=predicate == "age")
        ]
        if not any(
            item.value == value.value
            and item.precision == value.precision
            and (item.earliest, item.latest) == (value.earliest, value.latest)
            and (
                value.original is None or source_view(item.original) == source_view(value.original)
            )
            for item in witnesses
        ):
            return False
        return predicate == "age" or any(
            mark.lastgroup == predicate for mark in DATE_CUES.finditer(source_view(quote))
        )
    if not value.value or not (targets := list(name_spans(quote, value.value))):
        return False
    if predicate in PLACE:
        return bool(list(name_spans(quote, name)))
    subjects = list(name_spans(quote, name))
    if not any(b <= c or d <= a for a, b in subjects for c, d in targets):
        return False
    shadow = source_view(quote)
    patterns = [LINK.get(predicate, ""), ROLE_WORDS.get(predicate, "")]
    if predicate in {"father", "mother", "parent"}:
        patterns.extend([ROLE_WORDS["parent"], r"сын|дочь"])
    if (
        predicate == "spouse"
        and re.search(r"\bжених\b", shadow)
        and re.search(r"\bневеста\b", shadow)
    ):
        return True
    return any(re.search(r"\b(?:" + pattern + r")\b", shadow) for pattern in patterns if pattern)


def _years(value):
    if value.precision == "unknown":
        return None
    bounds = (value.earliest, value.latest) if value.precision == "range" else (value.value,) * 2
    matches = [YEAR.fullmatch(part or "") for part in bounds]
    if not all(matches):
        return None
    radius = 1 if value.precision == "approximate" else 0
    return (int(matches[0][1]) - radius, int(matches[1][1]) + radius)


def _overlap(a, b):
    return max(a[0], b[0]) <= min(a[1], b[1])


def _independent(a, b):
    return {(*_source(ref), ref["quote"]) for ref in a.refs}.isdisjoint(
        {(*_source(ref), ref["quote"]) for ref in b.refs}
    )


def _age_intervals(items):
    for age in items:
        if age.predicate != "age":
            continue
        bounds = (
            (age.value.earliest, age.value.latest)
            if age.value.precision == "range"
            else (age.value.value,) * 2
        )
        years = [AGE_YEARS.fullmatch(bound or "") for bound in bounds]
        if not all(years) or int(years[1][1]) > 130:
            continue
        for event in items:
            if event.predicate in {"birth_date", "baptism_date"} or event.predicate not in EVENT:
                continue
            if (period := _years(event.value)) and any(
                _source(x) == _source(y) for x in event.refs for y in age.refs
            ):
                # Approximate ages contribute only soft support. Never infer a birth date.
                tolerance = 2 if age.value.precision == "approximate" else 1
                yield (
                    age,
                    event,
                    (
                        period[0] - int(years[1][1]) - 1 - tolerance,
                        period[1] - int(years[0][1]) + tolerance,
                    ),
                )


def comparison_signals(left, right):
    a_items, b_items = _evidence(left), _evidence(right)
    signals = {}
    full_name = False
    partial_name = False
    for a in a_items:
        for b in b_items:
            pair = (a.id, b.id)
            if a.predicate == b.predicate == "name":
                x, y = a.key.split(), b.key.split()
                if a.key and (a.key == b.key or len(x) == len(y) == 3 and sorted(x) == sorted(y)):
                    signals[pair] = "name"
                    full_name |= len(set(x)) >= 2
                elif (
                    len(x) == len(y) == 3
                    and x[:2] == y[:2]
                    or min(len(x), len(y)) == 2
                    and set(x) < set(y)
                    or min(len(x), len(y)) == 2
                    and set(y) < set(x)
                ):
                    signals[pair] = "name"
                    partial_name = True
            elif a.predicate in EVENT and b.predicate in EVENT:
                ax, bx = _years(a.value), _years(b.value)
                if not ax or not bx or not _independent(a, b):
                    continue
                if a.predicate == b.predicate and a.predicate in VITAL:
                    if not _overlap(ax, bx):
                        signals[pair] = (
                            "date_conflict"
                            if a.value.precision == b.value.precision == "exact"
                            else "date_review"
                        )
                    elif (
                        a.value.value == b.value.value
                        and a.value.precision == b.value.precision == "exact"
                        and a.value.value
                        and len(a.value.value) == 10
                    ):
                        signals[pair] = "vital"
                elif (a.predicate == "death_date" and ax[1] < bx[0]) or (
                    b.predicate == "death_date" and bx[1] < ax[0]
                ):
                    signals[pair] = (
                        "life_conflict"
                        if a.value.precision == b.value.precision == "exact"
                        else "date_review"
                    )
            elif a.predicate == b.predicate and a.predicate in FAMILY and _independent(a, b):
                x, y = a.key.split(), b.key.split()
                if min(len(x), len(y)) < 2:
                    continue
                if x == y:
                    signals[pair] = "family"
                elif a.predicate == "spouse":
                    signals[pair] = "spouse_review"
                elif a.predicate == "child":
                    signals[pair] = "child_review"
                elif (
                    a.predicate in {"father", "mother"}
                    and not set(x) & set(y)
                    and sum(i.predicate == a.predicate for i in a_items) == 1
                    and sum(i.predicate == b.predicate for i in b_items) == 1
                ):
                    signals[pair] = "parent_conflict"
            elif a.predicate == b.predicate and a.predicate in PLACE and a.key and a.key == b.key:
                signals[pair] = "place"
    for a, event_a, ax in _age_intervals(a_items):
        for b, event_b, bx in _age_intervals(b_items):
            if _independent(event_a, event_b):
                signal = "time" if _overlap(ax, bx) else "age_review"
                signals.setdefault((a.id, b.id), signal)
                signals.setdefault((event_a.id, event_b.id), signal)
    return a_items, b_items, signals, full_name, partial_name


def _excerpt(item, quote):
    if len(quote) <= 180:
        return quote
    position = quote.find(item.value.original or item.value.value or "")
    if position < 110:
        return quote[:179] + "…"
    return quote[:60] + "…" + quote[position - 40 : position + 78] + "…"


def compact_side(side, items, priority):
    # Keep a bounded model request. Full evidence remains in the existing API response.
    selected = sorted(items, key=lambda item: (item.predicate != "name", priority.get(item.id, 3)))[
        :6
    ]
    return {
        "mention_id": side.get("mention_id"),
        "evidence": {
            item.id: {
                "predicate": item.predicate,
                "value": {
                    key: value[:128]
                    for key, value in item.value.model_dump(exclude_none=True).items()
                },
                "source_refs": [
                    {
                        "document_id": ref.get("document_id"),
                        "page_id": ref.get("page_id"),
                        "quote": _excerpt(item, ref["quote"]),
                    }
                    for ref in item.refs[:1]
                ],
            }
            for item in selected
        },
    }
