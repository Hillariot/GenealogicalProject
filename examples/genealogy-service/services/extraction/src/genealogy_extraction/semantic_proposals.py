"""Re-prove a proposed row using original clauses and participant addresses.

Keep the proposal separate from the CPU claim list. Model text, supplied line
numbers and extracted dates never serve as evidence by themselves.
"""

import re

from genealogy_extraction import semantic_grounding as grammar
from genealogy_extraction.semantic_family import clauses

PARENT_ROLE = re.compile(
    r"@0@ (?:[—–-] |был[а]? |является |приходится )?(?:родн(?:ая|ой|ым) )?(?:отец|мать|отцом|матерью|родитель|родителем) @1@"
)
CHILD_ROLE = re.compile(
    r"@0@ (?:[—–-] |был[а]? |является |приходится )?(?:родн(?:ая|ой|ым) )?(?:сын|дочь|сыном|дочерью) @1@"
)
PARENTS_OF = re.compile(r"родители @0@ (?:[—–-]|:) @1@ и @2@")
PARENT_NEXT = re.compile(r"(?:его|ее) (?:родная |родной )?(?:мать|отец) [—–-] @0@")
UNION = re.compile(
    r"@0@ (?:стал мужем|стала женой|зарегистрировал[аи]? брак с|сочетал(?:ся|ась) браком с) @1@(?: %0%)?"
)
DATE_ROLE = {
    "birth_date": re.compile(r"@0@ (?:появил(?:ся|ась) на свет|родил(?:ся|ась) в) %0%"),
    "death_date": re.compile(r"@0@ (?:уш[её]л из жизни|ушла из жизни|скончал(?:ся|ась) в) %0%"),
}


def gaps(rec, source):
    """Ask by missing role even when a different event was already found."""
    for c in clauses(source, rec):
        if not c.people:
            continue
        if grammar.DENIAL.search(c.body) or grammar.UNCERTAINTY.search(c.body):
            continue
        if re.search(r"родители @0@ [—–:-]|родн\w* (?:мать|отец)|родител(?:ем|ями)", c.body):
            if not any(
                k in {"parent", "biological_parent"} and c.start < hi <= c.end
                for k, _, _, _, _, hi in rec.claims
            ):
                rec.issues.add("parent")
        if UNION.fullmatch(c.body):
            rec.issues.add("marriage")
        if any(pattern.fullmatch(c.body) for pattern in DATE_ROLE.values()):
            rec.issues.add("event")


def omitted_slots(source, rec, kind, claims):
    """Count gaps in a source enumeration without creating any proof from it."""
    if kind == "constraint":
        return 0
    from genealogy_extraction.semantic_v4 import evidence_key

    addresses = {claim[:4] for claim in claims}
    missing = sum(
        evidence_key(kind, claim) is not None
        and claim[:4] not in addresses
        and not (
            claim[0] == "spouse"
            and any(k == "marriage_date" and (a, b) == claim[1:3] for k, a, b, _ in addresses)
        )
        for claim in rec.proposals
    )
    for c in clauses(source, rec):
        refs = [m.ref for m in c.people]
        if kind == "parent" and PARENTS_OF.fullmatch(c.body):
            missing += sum(("parent", p, refs[0], None) not in addresses for p in refs[1:])
        if kind == "marriage" and UNION.fullmatch(c.body) and c.dates:
            missing += ("marriage_date", *sorted(refs), c.dates[0][2]) not in addresses
        if kind == "event":
            for predicate, pattern in DATE_ROLE.items():
                if pattern.fullmatch(c.body):
                    missing += (predicate, refs[0], None, c.dates[0][2]) not in addresses
    return missing


def prove(source, rec, kind, row):
    """Return one uniquely located, independently checked source proposition."""
    from genealogy_extraction.semantic_v4 import NEG, evidence_key

    if kind == "constraint":
        return None
    refs = set(row[1:2] if kind == "event" else row[:2])
    if not refs <= {m.ref for m in rec.mentions}:
        return None
    # These are generated from the source layout, never from cached model output.
    for claim in rec.proposals:
        if evidence_key(kind, claim) == row:
            return claim
        if (
            kind == "event"
            and row[0] in {"birth_place", "death_place"}
            and claim[:2] == row[:2]
            and grammar.supported_place(claim[3], row[2])
        ):
            # Always materialize the spelling actually printed in the source.
            return claim
    previous = None
    for c in clauses(source, rec):
        if (
            grammar.DENIAL.search(c.body)
            or grammar.UNCERTAINTY.search(c.body)
            or NEG.search(c.body)
        ):
            previous = None
            continue
        ids = [m.ref for m in c.people]
        if kind == "parent":
            a, b = row
            if len(ids) == 2 and (
                (ids == [a, b] and PARENT_ROLE.fullmatch(c.body))
                or (ids == [b, a] and CHILD_ROLE.fullmatch(c.body))
            ):
                return ("parent", a, b, None, c.start, c.end)
            if PARENTS_OF.fullmatch(c.body) and a in ids[1:] and b == ids[0]:
                return ("parent", a, b, None, c.start, c.end)
            if (
                previous
                and ids == [a]
                and PARENT_NEXT.fullmatch(c.body)
                and previous.people[0].ref == b
            ):
                return ("parent", a, b, None, previous.start, c.end)
        elif kind == "event":
            predicate, ref, value = row
            if (
                ids == [ref]
                and predicate in DATE_ROLE
                and DATE_ROLE[predicate].fullmatch(c.body)
                and value
                and value == c.dates[0][2]
            ):
                return (predicate, ref, None, value, c.start, c.end)
        elif kind == "marriage":
            a, b, value = row
            if sorted(ids) == [a, b] and UNION.fullmatch(c.body):
                if value is None:
                    return ("spouse", a, b, None, c.start, c.end)
                if len(c.dates) == 1 and value == c.dates[0][2]:
                    return ("marriage_date", a, b, value, c.start, c.end)
        previous = (
            c
            if re.fullmatch(
                r"@0@ (?:упомянут[а]?|указан[а]?|записан[а]?) в (?:книге|выписке|метрике)", c.body
            )
            else None
        )
    return None


def reconstruct(source, records, evidence, bounds):
    """Reject altered identity, value or range before publishing cached rows."""
    from genealogy_extraction.semantic_v4 import evidence_key

    checked = {}
    for claim in evidence:
        predicate, a, b, _, lo, hi = claim
        rec = next((r for r in records if r.start <= lo < hi <= r.end), None)
        if not rec or rec.revision < 2 or not bounds[0] <= lo < hi <= bounds[1]:
            raise ValueError("Invalid evidence range")
        kind = "parent" if predicate == "parent" else "marriage" if b else "event"
        row = evidence_key(kind, claim)
        if not row or prove(source, rec, kind, row) != tuple(claim):
            raise ValueError("Unverified model proposal")
        extra = checked.setdefault(rec.start, [])
        if predicate == "marriage_date":
            extra.append(("spouse", a, b, None, lo, hi))
        extra.append(tuple(claim))
    return checked
