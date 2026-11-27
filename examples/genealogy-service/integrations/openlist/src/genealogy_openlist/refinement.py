"""Source-specific criterion alignment over reusable C-01/C-03 comparison primitives."""

from genealogy_matching.models import HistoricalDate, NameParts
from genealogy_matching.names import RussianNameNormalizer
from genealogy_search.combined import (
    PENALTIES,
    WEIGHTS,
    CombinedConfig,
    RelevanceFactor,
    TextCriterion,
    date_interval,
    digest,
    place_match,
)
from genealogy_search.fulltext import verified_matches

from .backend_models import AdapterRelevance

COMPONENTS = ("surname", "given_name", "patronymic")
CHARACTERISTICS = {
    "occupation",
    "social_status",
    "social_origin",
    "nationality",
    "education",
    "party_membership",
    "citizenship",
    "notes",
    "historical_details",
}


def refine(extraction, plan, config):
    """Keep every alternative. Negative relevance never deletes a person candidate."""
    query = plan.request.criteria
    assertions = extraction.record.assertions
    factors = []
    normalizer = RussianNameNormalizer()
    compare_config = CombinedConfig(approximate_years=config.approximate_years)

    def assess(code, group, requested, evidence, compare, *, count=1):
        known = [
            a
            for a in evidence
            if a.value.precision != "unknown"
            and a.value.value is not None
            or isinstance(a.value, HistoricalDate)
            and a.value.precision == "range"
        ]
        evaluated = [(a, *compare(a)) for a in known]
        positive_credit = max(
            (credit for _, state, credit, _ in evaluated if state == "positive"), default=0
        )
        for kind in ("positive", "negative", "uncertain"):
            selected = [
                (a, credit, detail) for a, state, credit, detail in evaluated if state == kind
            ]
            if not selected:
                continue
            credit = max(v[1] for v in selected)
            if kind == "uncertain":
                # Alternatives share a single criterion cap. Keep their evidence,
                # but credit only what a stronger positive has not already earned.
                credit = max(0, credit - positive_credit)
            impact = (
                credit * WEIGHTS[group] / count if kind != "negative" else -PENALTIES[group] / count
            )
            factors.append(
                RelevanceFactor(
                    criterion=code,
                    kind=kind,
                    requested=requested,
                    description="; ".join(dict.fromkeys(v[2] for v in selected)),
                    impact=impact,
                    evidence_ids=tuple(v[0].id for v in selected),
                    values=tuple(v[0].model_dump(mode="json") for v in selected),
                )
            )
        missing = [a for a in evidence if a not in known]
        if not known or missing:
            factors.append(
                RelevanceFactor(
                    criterion=code,
                    kind="missing",
                    requested=requested,
                    impact=0,
                    description="No comparable structured value; absence is not a contradiction",
                    evidence_ids=tuple(a.id for a in missing),
                    values=tuple(a.model_dump(mode="json") for a in missing),
                )
            )

    def compare_name(wanted, actual, role):
        if role == "full":
            comparison = normalizer.compare(wanted, actual).full
        else:
            comparison = getattr(
                normalizer.compare(
                    None,
                    None,
                    left_parts=NameParts(**{role: wanted}),
                    right_parts=NameParts(**{role: actual}),
                ),
                role,
            )
        if comparison.kind in {"exact", "orthographic"}:
            return "positive", 1, "C-01 normalized spelling correspondence; identity unassessed"
        if comparison.kind == "dictionary":
            return "uncertain", 0.94, "C-01 direct dictionary variant; identity unassessed"
        if comparison.kind in {"abbreviation", "tentative", "fuzzy", "insufficient"}:
            return "uncertain", 0, "Insufficient or hypothetical spelling correspondence"
        return "negative", 0, "Different explicit name values retained for review"

    name_start = len(factors)
    named = [(r, getattr(query, r)) for r in COMPONENTS if getattr(query, r)]
    if not named and query.text:
        named = [("full_name", query.text)]
    for role, wanted in named:
        assess(
            "name." + role,
            "name",
            {"value": wanted},
            [a for a in assertions if a.predicate == role],
            lambda a, w=wanted, r=role: compare_name(
                w, a.value.value, "full" if r == "full_name" else r
            ),
            count=len(named),
        )

    # Full alternative names are OR hypotheses, never another independent score group.
    if query.alternative_spellings:
        available = [
            a
            for a in assertions
            if a.predicate == "full_name" and a.value.precision != "unknown" and a.value.value
        ]
        full_values = [(a.value.value, (a.id,)) for a in available]
        explicit = {
            role: [
                a
                for a in assertions
                if a.predicate == role and a.value.precision == "exact" and a.value.value
            ]
            for role in COMPONENTS
        }
        if all(len(explicit[r]) == 1 for r in COMPONENTS):
            full_values.append(
                (
                    " ".join(explicit[r][0].value.value for r in COMPONENTS),
                    tuple(explicit[r][0].id for r in COMPONENTS),
                )
            )
        matched = [
            (value, ids)
            for value, ids in full_values
            if len(value) <= 512
            and any(
                compare_name(spelling, value, "full")[0] == "positive"
                for spelling in query.alternative_spellings
            )
        ]
        if matched:
            primary = max(0, sum(f.impact for f in factors[name_start:] if f.impact > 0))
            factors[name_start:] = [
                f.model_copy(
                    update={
                        "kind": "uncertain",
                        "impact": 0,
                        "description": f.description + "; alternative name matched",
                    }
                )
                if f.kind == "negative"
                else f
                for f in factors[name_start:]
            ]
            factors.append(
                RelevanceFactor(
                    criterion="name.alternative_spellings",
                    kind="uncertain",
                    description="An explicitly supplied full alternative matches structured name values",
                    requested={"values": query.alternative_spellings},
                    impact=max(0, WEIGHTS["name"] * 0.94 - primary),
                    evidence_ids=tuple(sorted({i for _, ids in matched for i in ids})),
                )
            )
        elif not named:
            factors.append(
                RelevanceFactor(
                    criterion="name.alternative_spellings",
                    kind="missing",
                    impact=0,
                    requested={"values": query.alternative_spellings},
                    description="No matching explicit full name; title order is not guessed",
                )
            )

    for i, date in enumerate(query.dates):
        wanted = date_interval(date.date, config.approximate_years)

        def compare_date(a, requested=date.date, interval=wanted):
            actual = date_interval(a.value, config.approximate_years)
            if not interval or not actual:
                return "uncertain", 0, "Date has no comparable numeric interval"
            calendars = (requested.calendar, a.value.calendar)
            if calendars[0] != calendars[1] and "unknown" not in calendars:
                return "uncertain", 0, "Different calendars; no implicit conversion"
            overlaps = max(interval[0], actual[0]) <= min(interval[1], actual[1])
            if "unknown" in calendars:
                return (
                    "uncertain",
                    0.4 if overlaps else 0,
                    "Calendar unspecified; numeric overlap is provisional",
                )
            if not overlaps:
                if "approximate" in {requested.precision, a.value.precision}:
                    return (
                        "uncertain",
                        0,
                        "Approximate date outside configured window; not a contradiction",
                    )
                return "negative", 0, "Disjoint date intervals in the same explicit calendar"
            exact = (
                requested.precision == a.value.precision == "exact"
                and requested.value == a.value.value
            )
            return (
                "positive" if exact else "uncertain",
                1 if exact else 0.8,
                "Equal date" if exact else "Overlapping partial, approximate or range dates",
            )

        # event dates of different roles are not interchangeable.
        assess(
            f"dates[{i}]:{date.semantic}",
            "date",
            date.model_dump(mode="json"),
            [
                a
                for a in assertions
                if a.predicate == date.semantic + "_date" and isinstance(a.value, HistoricalDate)
            ],
            compare_date,
            count=len(query.dates),
        )

    for i, place in enumerate(plan.places):
        semantic = place.criterion.semantic
        predicates = (
            {"birth_place", "death_place", "residence"}
            if semantic == "unspecified"
            else {"residence", "residence_place"}
            if semantic == "residence"
            else {semantic + "_place"}
        )

        def compare_place(a, criterion=place.criterion):
            if len(a.value.value) > 512:
                return (
                    "uncertain",
                    0,
                    "Place exceeds the existing normalizer bound; original retained",
                )
            credit = place_match(criterion.value, a.value.value, compare_config)
            if criterion.semantic == "unspecified":
                return (
                    "uncertain",
                    credit * 0.8,
                    "Unspecified place role; no subject location inferred",
                )
            if credit:
                return "positive", credit, "C-03 normalized literal place correspondence"
            return (
                "negative",
                0,
                "Different explicit place strings; historical geography unresolved",
            )

        assess(
            f"places[{i}]:{semantic}",
            "place",
            place.criterion.model_dump(mode="json"),
            [a for a in assertions if a.predicate in predicates],
            compare_place,
            count=len(plan.places),
        )

    contexts = [c.text for c in plan.request.characteristics]
    if any(getattr(query, r) for r in COMPONENTS) and query.text:
        contexts.append(query.text)
    for i, text in enumerate(contexts):
        prepared = TextCriterion(text=text, requirement="preferred").prepared()

        def compare_text(a, prepared=prepared):
            matched = verified_matches(a.value.value, prepared)
            return (
                "uncertain",
                0.5 if matched else 0,
                (
                    "Literal structured context contains requested terms; characteristic role unverified"
                    if matched
                    else "No requested terms in this field; not a historical contradiction"
                ),
            )

        assess(
            f"characteristics[{i}]",
            "text",
            {"text": text},
            [a for a in assertions if a.predicate in CHARACTERISTICS],
            compare_text,
            count=len(contexts),
        )
    for i, relative in enumerate(query.relatives):
        factors.append(
            RelevanceFactor(
                criterion=f"relatives[{i}]",
                kind="uncertain",
                impact=0,
                requested=relative.model_dump(mode="json"),
                description="Relative semantics are not extracted; shared surnames do not establish kinship",
            )
        )
    for assertion in assertions:
        if assertion.contradicts_ids:
            factors.append(
                RelevanceFactor(
                    criterion="source_contradiction",
                    kind="negative",
                    impact=0,
                    description="Source alternatives retained for researcher review",
                    evidence_ids=(assertion.id, *assertion.contradicts_ids),
                )
            )
    grouped = {
        kind: tuple(f for f in factors if f.kind == kind)
        for kind in ("positive", "negative", "missing", "uncertain")
    }
    return AdapterRelevance(
        score=round(max(0, min(100, sum(f.impact for f in factors))), 6),
        configuration_sha256=digest(
            [
                "b-04.6-1",
                config.model_dump(mode="json"),
                normalizer.dictionary.model_dump(mode="json"),
                WEIGHTS,
                PENALTIES,
            ]
        ),
        positives=grouped["positive"],
        negatives=grouped["negative"],
        missing=grouped["missing"],
        uncertain=grouped["uncertain"],
    )
