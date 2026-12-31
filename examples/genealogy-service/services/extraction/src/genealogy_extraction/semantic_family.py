"""Conservative record-local event binding. Markers are internal, never citations."""

import re
from dataclasses import dataclass

from genealogy_extraction import semantic_grounding as grammar


@dataclass
class Clause:
    start: int
    end: int
    body: str
    people: list
    dates: list


def clauses(text, rec):
    from genealogy_extraction.semantic_v4 import folded

    spans = grammar.sentences(text, rec.start, rec.end)
    if rec.revision >= 3:
        from genealogy_extraction.semantic_frames import clause_ranges

        spans = clause_ranges(text, spans)
    for start, end in spans:
        people = [m for m in rec.mentions if start <= m.start < m.end <= end]
        dates = [d for d in rec.dates if start <= d[0] < d[1] <= end]
        tags = [(m.start, m.end, f"@{i}@") for i, m in enumerate(people)]
        tags.extend((a, b, f"%{i}%") for i, (a, b, _) in enumerate(dates))
        body = []
        cursor = start
        for a, b, tag in sorted(tags):
            # Source text cannot inject internal addresses.
            body.extend((text[cursor:a].replace("@", " ").replace("%", " "), tag))
            cursor = b
        body.append(text[cursor:end].replace("@", " ").replace("%", " "))
        yield Clause(
            start, end, " ".join(folded("".join(body)).split()).rstrip(".!"), people, dates
        )


def matches(a, b):
    from genealogy_extraction.semantic_v4 import identity_key

    x, y = identity_key(a.name), identity_key(b.name)
    if min(len(x), len(y)) < 2:
        return False
    return all(
        grammar.record_name_forms(i) & grammar.record_name_forms(j)
        for i, j in zip(x, y, strict=False)
    )


def local_name_match(a, b):
    """Match an occurrence in a *bounded correction scope*, not globally.

    Incomplete names require a dictionary-backed shared given-name lemma.
    The caller must enforce uniqueness among the original assertion's names.
    """
    from genealogy_extraction.evidence_values import _russian_morphology
    from genealogy_extraction.semantic_v4 import identity_key

    if a.ref == b.ref or matches(a, b):
        return True
    x, y = identity_key(a.name), identity_key(b.name)
    if not x or not y or min(len(x), len(y)) != 1:
        return False
    try:
        analyzer = _russian_morphology()
    except ImportError:
        return False

    def lemmas(word):
        return {p.normal_form for p in analyzer.parse(word) if p.is_known and "Name" in p.tag}

    return bool(lemmas(x[0]) & lemmas(y[0]))


def partner(pair, ref):
    found = [m for m in pair if matches(m, ref)]
    return found[0] if len(found) == 1 else None


# A list item must be consumed completely. A witness, a nephew or a subsequent
# independent marriage cannot silently become the next child.
ITEM = re.compile(
    rf"(?:(?:сын|дочь|ребенок) )?{grammar.NAME}"
    rf"(?: \({grammar.DATE}\)|(?:,? (?:{grammar.BORN} |[—–-] )?){grammar.DATE})?"
    r"(?: в (?:селе |городе |деревне )?[а-я-]+)?"
)
SEPARATOR = re.compile(r"(?:[,;] (?:и |а )?| и )")
GROUP = re.compile(
    r"(?:их (?:родные |общие )?дети|родные дети супругов|"
    r"у (?:них|супругов|этой пары) было (?P<count>двое|трое|четверо) детей|"
    r"(?P<birth>(?:у (?:супругов|этой пары|них)|в браке) родились))[:—–-]? (?P<tail>.+)"
)
SURNAME = re.compile(
    r"после (?:заключения |регистрации )?(?:брака|замужества) (?:@0@|она) (?:приняла|носила) фамилию ([а-я-]+)"
)


def family_evidence(text, rec):
    """Use the existing family grammar with occurrence IDs, before global identity."""
    from genealogy_extraction.semantic_pairs import UNION_AND_DIVORCE
    from genealogy_extraction.semantic_v4 import ISO, NEG

    pair = child = None
    pair_start = rec.start
    parent_role = None
    annotations = []
    qualifiers = set()
    biographies = []
    observed = {f[:4] for f in rec.claims}
    resolved = set()
    gaps = set()
    for clause in clauses(text, rec):
        body, people, dates = clause.body, clause.people, clause.dates
        start, end = clause.start, clause.end

        def add(kind, a, b=None, value=None, low=start, high=end):
            key = (kind, a.ref, b.ref if b else None, value)
            if a != b and key not in observed:
                observed.add(key)
                rec.claims.append((*key, low, high))

        def event(kind, a, number, b=None, low=start, dates=dates, add=add):
            value = dates[int(number)][2]
            if ISO.fullmatch(value or ""):
                add(kind, a, b, value, low)

        # Only the two immediately preceding single-person biographies
        # can supply the antecedents of an explicit pair announcement.
        history = biographies
        biographies = []
        if re.fullmatch(r"@0@ родил(?:ся|ась) %0%(?: в [а-я -]+)?", body):
            biographies = [*history[-2:], people[0]]
        if grammar.BIRTH_LIST_LABEL.fullmatch(body) and annotations:
            for m, value, lo in annotations:
                if ISO.fullmatch(value or ""):
                    add("birth_date", m, value=value, low=lo)
            annotations.clear()
            pair = child = None
            continue
        if NEG.search(body) or grammar.DENIAL.search(body) or grammar.UNCERTAINTY.search(body):
            # "Не сын X" and "не ... отождествлять с Y" are separate
            # constraints. A relative clause about Y can still affirm a date.
            if (
                len(people) == 3
                and grammar.IDENTITY_DENIAL.search(body)
                and re.search(r"не является (?:сыном|дочерью) @1@", body)
            ):
                a, b, c = people
                rec.constraints.extend(
                    [
                        ("no_parent", b.ref, a.ref, start, end),
                        ("different", a.ref, c.ref, start, end),
                    ]
                )
                if found := re.search(r"@2@, родивш(?:имся|ейся) %(\d+)%$", body):
                    event("birth_date", c, found[1])
                if child and matches(child, a):
                    rec.bindings[a.ref] = child.ref
            pair = child = None
            annotations.clear()
            continue
        for pattern in grammar.BIRTH_FORMS:
            for born in pattern.finditer(body):
                if born["event"] != "родились" and not re.search(
                    r"около|примерно|приблизительно|ориентировочно|между", body
                ):
                    event("birth_date", people[int(born["name"][1:-1])], born["date"][1:-1])
        if (
            child
            and len(people) == 1
            and (relation := re.match(r"(?:(его|ее) )?(отец|мать)\s*[:—–-]\s*@0@(?:,|$)", body))
        ):
            if relation[1] or (parent_role and parent_role != relation[2]):
                add("parent", people[0], child, low=child.start)
                parent_role = relation[2]
                resolved.add("parent")
                continue
        if (
            pair
            and child
            and (label := re.fullmatch(r"отец этого ([а-я-]+) — @0@, мать — @1@", body))
        ):
            if label[1] in grammar.record_name_forms(child.name.split()[0].casefold()) and all(
                partner(pair, ref) == adult for adult, ref in zip(pair, people, strict=True)
            ):
                rec.bindings.update(
                    {ref.ref: adult.ref for adult, ref in zip(pair, people, strict=True)}
                )
            child = pair = None
            continue
        if child and grammar.PREVIOUS_PARENTS.fullmatch(body):
            pair = people
            pair_start = start
            continue
        previous = child
        child = None
        parent_role = None
        if (
            len(history) == 2
            and not matches(*history)
            and re.fullmatch(r"(?:дата брака этой пары —|они вступили в брак) %0%", body)
        ):
            pair = history
            pair_start = pair[0].start
            add("spouse", *pair, low=pair_start)
            event("marriage_date", pair[0], 0, pair[1], low=pair_start)
            resolved.add("marriage")
            continue
        if pair and re.fullmatch(r"дата их брака — %0%", body):
            add("spouse", *pair, low=pair_start)
            event("marriage_date", pair[0], 0, pair[1], low=pair_start)
            resolved.add("marriage")
            continue
        if re.fullmatch(
            r"@0@, родивш(?:ийся|аяся) %0%, и @1@, родивш(?:ийся|аяся) %1%, вступили в брак %2%",
            body,
        ):
            pair = people
            pair_start = start
            add("spouse", *pair)
            event("marriage_date", pair[0], 2, pair[1])
            resolved.add("marriage")
            continue
        if (
            pair
            and re.fullmatch(r"(?:в семейной записи прямо указано: )?супруги — @0@ и @1@", body)
            and all(partner(pair, m) == p for p, m in zip(pair, people, strict=True))
        ):
            rec.bindings.update({m.ref: p.ref for p, m in zip(pair, people, strict=True)})
            continue
        if (
            pair
            and body.startswith("@0@ родилась %0%; ")
            and SURNAME.fullmatch(body.partition("; ")[2])
            and len(people) == 1
            and (prior := partner(pair, people[0]))
        ):
            rec.bindings[people[0].ref] = prior.ref
            add(
                "married_surname", people[0], value=text[start:end].strip().rstrip(".!").split()[-1]
            )
            continue
        if len(people) == 1 and re.fullmatch(
            r"(?:в [а-я -]+ указан[а]? )?@0@,? (?:родился|родилась|родивш\w+) %0%(?: в [а-я -]+)?",
            body,
        ):
            child = people[0]
            if pair and (prior := partner(pair, child)):
                rec.bindings[child.ref] = prior.ref
                continue
        if SURNAME.fullmatch(body):
            person = people[0] if people else previous
            if person and pair and (prior := partner(pair, person)):
                rec.bindings[person.ref] = prior.ref
                add(
                    "married_surname",
                    person,
                    low=start if people else person.start,
                    value=text[start:end].strip().rstrip(".!").split()[-1],
                )
                continue
        if rec.revision >= 6 and (combined := UNION_AND_DIVORCE.fullmatch(body)):
            add("spouse", *people)
            add("divorce", *people)
            if combined["wedding"] is not None:
                event("marriage_date", people[0], combined["wedding"], people[1])
            before, after = combined["before"], combined["after"]
            if (before is None) != (after is None):
                event("divorce_date", people[0], before or after, people[1])
            pair = child = None
            resolved.add("marriage")
            continue
        compact = grammar.ANNOTATION.sub(r"\1", body)
        # A parenthesized date qualifies the mention. It is not a birth
        # without an explicit event label, and is never the date of the union.
        note_dates = [dates[int(i[2][1:-1])][:2] for i in grammar.ANNOTATION.finditer(body)]
        registered = grammar.REGISTERED.fullmatch(compact)
        certificate = grammar.CERTIFICATE.fullmatch(compact)
        if len(people) == 2 and (registered or certificate):
            pair = people
            pair_start = start
            add("spouse", *pair)
            if registered:
                event("marriage_date", pair[0], registered[1] or registered[2], pair[1])
            # A certificate can be issued long after the wedding.
            qualifiers.update(note_dates)
            resolved.add("marriage")
            continue
        roles = grammar.ANNOTATED_ROLES.fullmatch(compact)
        household = grammar.NAMED_FAMILY.fullmatch(compact)
        named = grammar.NAMED_PARENTS.fullmatch(compact)
        family = grammar.FAMILY.fullmatch(compact)
        if (
            roles
            and roles[2] != roles[4]
            or grammar.ORIGIN.fullmatch(compact)
            or grammar.ROLES.fullmatch(compact)
            or re.fullmatch(r"(?:в записи о детях указаны )?оба родителя: @0@ и @1@", body)
        ):
            pair = people
            pair_start = start
            qualifiers.update(note_dates)
            annotations = [
                (people[int(i[1][1:-1])], dates[int(i[2][1:-1])][2], start)
                for i in grammar.ANNOTATION.finditer(body)
            ]
            continue
        if len(people) == 2 and (wedding := grammar.RECORDED_MARRIAGE.fullmatch(body)):
            pair = people
            pair_start = start
            add("spouse", *pair)
            event("marriage_date", pair[0], wedding[3], pair[1])
            if wedding[4]:
                add("divorce", *pair)
                event("divorce_date", pair[0], wedding[4], pair[1])
            resolved.add("marriage")
            continue
        if pair and grammar.RECORD_CHILD.fullmatch(body):
            child = people[0]
            for adult in pair:
                add("parent", adult, people[0], low=pair_start)
            resolved.add("parent")
            continue
        if (
            pair
            and len(people) == 2
            and re.fullmatch(
                r"родителями (?:(?:обоих |этих )?детей|обоих) названы @0@ и @1@|родители этих детей — @0@ и @1@|отец детей — @0@, мать — @1@",
                body,
            )
        ):
            if all(partner(pair, m) == p for p, m in zip(pair, people, strict=True)):
                rec.bindings.update({m.ref: p.ref for m, p in zip(people, pair, strict=True)})
            pair = None
            continue
        if (
            pair
            and len(people) == 2
            and grammar.REGISTERED_MARRIAGE.fullmatch(body)
            and body.startswith("второй брак ")
        ):
            if prior := partner(pair, people[0]):
                rec.bindings[people[0].ref] = prior.ref
        if pair and (
            grammar.COUPLE_MARRIAGE.fullmatch(body) or grammar.NAMED_MARRIAGE_DATE.fullmatch(body)
        ):
            if not people or all(partner(pair, m) == p for p, m in zip(pair, people, strict=True)):
                for p, m in zip(pair, people, strict=False):
                    rec.bindings[m.ref] = p.ref
                if not people:
                    add("spouse", *pair, low=pair_start)
                    event("marriage_date", pair[0], 0, pair[1], low=pair_start)
                resolved.add("marriage")
                pair = None
                continue
        if len(people) == 2 and any(
            f[0] == "spouse"
            and f[1:3] == tuple(m.ref for m in people)
            and f[4] >= start
            and f[5] <= end
            for f in rec.claims
        ):
            pair = people
            pair_start = start
            annotations.clear()
            continue
        listed = GROUP.fullmatch(body) or grammar.DESCENDANTS.fullmatch(body)
        if named or household or family:
            pair = people[:2]
            pair_start = start
            if named and named["spouse"] or household and household["spouses"]:
                add("spouse", *pair)
            tail = (named or household or family)["tail"]
        elif pair and listed:
            tail = listed["tail"]
        else:
            if listed and not any(
                k == "parent" and start < hi <= end for k, _, _, _, lo, hi in rec.claims
            ):
                gaps.add("parent")
            pair = None
            annotations.clear()
            continue
        items = [
            ITEM.fullmatch(part) for part in SEPARATOR.split(re.sub(r", (?=родивш|%)", " ", tail))
        ]
        if not all(items) or (
            listed
            and listed.groupdict().get("count")
            and grammar.LIST_LIMITS[listed["count"]] != len(items)
        ):
            gaps.add("parent")
            pair = None
            continue
        qualifiers.update(note_dates)
        for item in items:
            minor = people[int(item[1])]
            for adult in pair:
                add("parent", adult, minor, low=pair_start)
            if item[2] is not None:
                annotations.append((minor, dates[int(item[2])][2], start))
            if item[3] is not None and (
                listed and listed.groupdict().get("birth") or "родивш" in item[0]
            ):
                event("birth_date", minor, item[3])
        # Include the children's dates even though household matching strips annotations.
        if named or household or family:
            annotations.extend(
                (people[int(i[1][1:-1])], dates[int(i[2][1:-1])][2], start)
                for i in grammar.ANNOTATION.finditer(body)
            )
        resolved.add("parent")
        if listed and listed.groupdict().get("birth"):
            resolved.add("marriage")
    if (
        all(
            (a, b) in qualifiers
            or any(v == value and lo <= a < b <= hi for _, _, _, v, lo, hi in rec.claims)
            for a, b, value in rec.dates
        )
        and rec.dates
    ):
        resolved.add("event")
    rec.issues.difference_update(resolved)
    rec.issues.update(gaps)
