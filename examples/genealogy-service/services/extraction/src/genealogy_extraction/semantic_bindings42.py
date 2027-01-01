"""Source addresses for additional review. Every binding is rebuilt from original clauses."""

import re
from itertools import combinations

from genealogy_extraction.semantic_family import clauses, matches
from genealogy_extraction.semantic_grounding import DENIAL, UNCERTAINTY
from genealogy_extraction.semantic_pairs import ADOPTION, NOT_FINAL, OTHER_ROLE
from genealogy_extraction.semantic_v4 import folded, identity_key

# Consume whole assertions. A role somewhere in the vicinity is insufficient.
SEP = r"\s*[:—–-]\s*"
FIELD = re.compile(
    rf"(?P<label>ребенок|сын|дочь|(?:биологический |кровный |приемный )?отец|(?:биологическая |кровная |приемная )?мать|супруг|супруга|муж|жена|"
    rf"усыновитель|усыновительница|усыновленный|удочеренная){SEP}@(?P<i>\d+)@"
)
PREFIX = re.compile(
    rf"(?P<qual>биологическ(?:ий|ая) |кровн(?:ый|ая) )?"
    rf"(?P<role>отец|мать|сын|дочь|ребенок|муж|жена|супруг|супруга) @0@{SEP}@1@"
)
BIRTH = re.compile(
    r"у (?P<spouses>супругов )?@0@ и @1@ (?:%0% )?родил(?:ся|ась) "
    r"(?:(?:сын|дочь|ребенок) )?@2@(?: %0%)?"
)
WHEN = r"(?:(?:в )?%0% )?"
AFTER = r"(?: (?:в )?%0%)?"
PASSIVE = re.compile(
    rf"{WHEN}@0@ (?:был[а]? )?(?:официально )?(?:усыновлен|удочерена) "
    rf"@1@(?: и @2@)?{AFTER}"
)
ACTIVE = re.compile(rf"{WHEN}@0@ и @1@ (?:официально )?(?:усыновили|удочерили) @2@{AFTER}")
COUPLE = re.compile(
    r"(?:супруги\s*[:—–-]?\s*@0@ и @1@|@0@ и (?:его (?:жена|супруга)|ее (?:муж|супруг)) @1@|"
    r"@0@ и @1@ (?:поженились|обвенчались|заключили брак|зарегистрировали брак)(?: %0%)?)"
)
DISSOLUTION = re.compile(
    rf"{WHEN}(?:они развелись|они расторгли (?:свой )?брак|"
    rf"(?:их )?брак (?:был )?расторгнут|(?:их )?развод (?:был )?(?:зарегистрирован|оформлен)){AFTER}"
)
OCCASION = r"(?:после (?:заключения брака|регистрации брака|брака|замужества|венчания)|при (?:заключении|регистрации) брака)"
SURNAME = re.compile(
    rf"(?:(?:{OCCASION} @0@|@0@ {OCCASION}) "
    rf"(?:(?:принял|взял|получил)а? (?:новую )?фамилию|стал[а]? носить фамилию|сменил[а]? (?:свою )?фамилию на) "
    rf"|@0@,? фамилия {OCCASION}{SEP})(?P<name>[а-я-]+)"
)


def distinct(people):
    """Do not decide which namesake or initial is meant."""
    if any("." in p.name or len(p.name.split()) < 2 for p in people):
        return False
    return not any(matches(left, right) for left, right in combinations(people, 2))


def fields(clause):
    body = clause.body
    # A named child followed by both explicitly labelled parents.
    if re.fullmatch(r"@0@, (?:отец|мать)\s*[:—–-].+", body):
        if not {"отец", "мать"} <= set(re.findall(r"[а-я]+", body)):
            return ()
        body = "ребенок: " + body
    parts = re.split(r"[,;]\s*|(?<=@) (?=(?:[а-я]+ ){0,1}[а-я]+\s*[:—–-])", body)
    if not 1 <= len(parts) <= 3 or len(parts) != len(clause.people):
        return ()
    pairs = []
    for i, part in enumerate(parts):
        match = FIELD.fullmatch(part)
        if not match or int(match["i"]) != i:
            return ()
        pairs.append((match["label"], clause.people[i]))
    return pairs


def register(block):
    if not block:
        return
    entries = [pair for _, pairs in block for pair in pairs]
    roles = dict(entries)
    if len(entries) != len(roles) or not distinct(roles.values()):
        return
    start, end = block[0][0].start, block[-1][0].end
    keys = roles.keys()
    children = keys & {"ребенок", "сын", "дочь"}
    parents = {key for key in keys if key.split()[-1] in {"отец", "мать"}}
    if len({key.split()[-1] for key in parents}) != len(parents):
        return
    if len(children) == 1 and parents and children | parents == keys:
        if "ребенок" not in children and (len(parents) != 2 or len(block) != 1):
            return
        child = roles[next(iter(children))]
        for label, person in entries:
            if label in parents:
                category = "parent"
                if label.startswith(("кровн", "биологическ")):
                    category = "biological_parent"
                elif label.startswith("приемн"):
                    category = "adoptive_parent"
                yield category, person.ref, child.ref, None, start, end
    elif keys in ({"муж", "жена"}, {"супруг", "супруга"}):
        yield "spouse", entries[0][1].ref, entries[1][1].ref, None, start, end
    elif (
        len(keys) == 2
        and keys & {"усыновитель", "усыновительница"}
        and keys & {"удочеренная", "усыновленный"}
    ):
        adult = next(person for label, person in entries if label.startswith("усыновител"))
        child = next(person for _, person in entries if person != adult)
        yield "adoptive_parent", adult.ref, child.ref, None, start, end


def bindings(text, rec):
    block = []
    prior = None
    for c in clauses(text, rec):
        # Do not carry a family or a pronoun across a paragraph boundary.
        previous = block[-1][0] if block else prior
        if previous and re.search(r"\n\s*\n", text[previous.end : c.start]):
            yield from register(block)
            block = []
            prior = None
        prev, prior = prior, None
        people = c.people
        body = c.body
        part = fields(c)
        if part:
            block.append((c, part))
            continue
        registered = list(register(block))
        yield from registered
        block = []
        if (
            len(registered) == 1
            and registered[0][0] == "spouse"
            and not people
            and DISSOLUTION.fullmatch(body)
        ):
            _, a, b, _, start, _ = registered[0]
            yield "divorce", a, b, None, start, c.end
            if len(c.dates) == 1 and c.dates[0][2]:
                yield "divorce_date", a, b, c.dates[0][2], start, c.end
        if len(people) > 3 or not distinct(people):
            continue
        if (
            DENIAL.search(body)
            or UNCERTAINTY.search(ADOPTION.sub("", body))
            or NOT_FINAL.search(body)
            or OTHER_ROLE.search(body)
        ):
            continue
        low, high = c.start, c.end
        if len(people) == 3 and (birth := BIRTH.fullmatch(body)):
            for adult in people[:2]:
                yield "parent", adult.ref, people[2].ref, None, low, high
            if birth["spouses"]:
                yield "spouse", people[0].ref, people[1].ref, None, low, high
        elif (
            len(people) == 3
            and re.fullmatch(r"(?:биологические |кровные )?родители @0@" + SEP + r"@1@ и @2@", body)
            and re.search(r"\b[а-я]+(?:вны|ичны|ича)\b", folded(people[0].name))
        ):
            category = "parent" if body.startswith("родители") else "biological_parent"
            for adult in people[1:]:
                yield category, adult.ref, people[0].ref, None, low, high
        elif len(people) == 2 and (prefix := PREFIX.fullmatch(body)):
            left, right = people
            role = prefix["role"]
            if role in {"жена", "муж", "супруга", "супруг"}:
                if not prefix["qual"]:
                    yield "spouse", left.ref, right.ref, None, low, high
            else:
                if not re.search(r"\b[а-я]+(?:вны|ичны|ича)\b", folded(left.name)):
                    continue
                adult, child = (right, left) if role in {"отец", "мать"} else (left, right)
                kind = "biological_parent" if prefix["qual"] else "parent"
                yield kind, adult.ref, child.ref, None, low, high
        elif PASSIVE.fullmatch(body) and all(
            re.search(r"\b[а-я]+(?:вной|ичной|ичем)\b", folded(m.name)) for m in people[1:]
        ):
            for adult in people[1:]:
                yield "adoptive_parent", adult.ref, people[0].ref, None, low, high
        elif ACTIVE.fullmatch(body):
            for adult in people[:2]:
                yield "adoptive_parent", adult.ref, people[2].ref, None, low, high
        elif len(people) == 2 and COUPLE.fullmatch(body):
            prior = c
            yield "spouse", people[0].ref, people[1].ref, None, low, high
        elif prev and not people and DISSOLUTION.fullmatch(body):
            a, b = prev.people
            yield "divorce", a.ref, b.ref, None, prev.start, high
            if len(c.dates) == 1 and c.dates[0][2]:
                yield "divorce_date", a.ref, b.ref, c.dates[0][2], prev.start, high
        elif len(people) == 1 and (change := SURNAME.fullmatch(body)):
            match = re.search(r"\b([А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)*)[.!]?\s*$", text[low:high])
            if (
                match
                and folded(match[1]) == change["name"]
                and change["name"] not in identity_key(people[0].name)
            ):
                yield "married_surname", people[0].ref, None, match[1], low, high
    yield from register(block)


def align_quote(source, quote):
    """Only whitespace may differ. Return the original slice, never generated text."""
    if not quote.strip() or len(quote) > 2 * len(source) + 32:
        return None
    # Collapse runs with a reversible offset map, without a model-controlled regex.
    compact = []
    starts = []
    for match in re.finditer(r"\s+|\S", source):
        compact.append(" " if match[0].isspace() else match[0])
        starts.append(match.start())
    starts.append(len(source))
    haystack = "".join(compact)
    needle = " ".join(quote.split())
    at = haystack.find(needle)
    if at < 0 or haystack.find(needle, at + 1) >= 0:
        return None
    return source[starts[at] : starts[at + len(needle)]]


def occurrence_id(value):
    """Normalize only the syntax of an explicit P address, never a name."""
    if isinstance(value, str) and re.fullmatch(r"P[0-9]{1,7}", value.strip(), re.I):
        return f"P{int(value.strip()[1:]):02}"
    return None


def canonical_row(source, rec, lo, hi, row, counts):
    if not isinstance(row, list) or len(row) != 5 or not isinstance(row[4], str) or not row[4]:
        return row
    k, a, b, v, q = row
    if not all(isinstance(x, str) or x is None for x in row[:4]):
        return row
    quote = align_quote(source[lo:hi], q)
    if not quote:
        # Do not accept even an exact hit if whitespace masks another occurrence.
        counts["invalid_quote"] += 1
        return None
    if quote != q:
        counts["aligned_whitespace"] += 1
    start = source.index(quote, lo, hi)
    mentions = [m for m in rec.mentions if start <= m.start < m.end <= start + len(quote)]

    def resolve(value):
        if not value:
            return value
        original = value
        value = " ".join(value.split())
        if key := occurrence_id(value):
            matches = [m for m in mentions if m.ref == key]
        else:
            matches = [
                m for m in mentions if " ".join(m.name.split()) == value and "." not in value
            ]
        if len(matches) != 1:
            counts["unresolved_mention"] += 1
            return original
        if matches[0].ref != original:
            counts["normalized_mention"] += 1
        return matches[0].ref

    before = counts["unresolved_mention"]
    first, second = resolve(a), resolve(b)
    if before != counts["unresolved_mention"]:
        return None
    return [k, first, second, v, quote]
