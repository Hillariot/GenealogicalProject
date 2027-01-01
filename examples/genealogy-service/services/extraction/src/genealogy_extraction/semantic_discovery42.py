"""Addressable local role groups. These are inputs to independent review only."""

import re
from functools import lru_cache

from genealogy_extraction.evidence_values import _russian_morphology
from genealogy_extraction.semantic_v4 import CUE, Mention, folded, wire_name

WORD = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
NAME = rf"{WORD}(?: +{WORD}){{0,2}}"
GROUP = rf"{NAME}(?:(?: *, *| +и +){NAME}){{0,15}}"
SEP = r" *[:—–-] *"
CHILD = {"сын", "дочь", "ребенок", "дети", "сыновья", "дочери"}
ADULT = {"отец", "мать", "родители", "усыновители", "усыновитель", "усыновительница"}
QUAL = {
    "биологический",
    "биологическая",
    "биологические",
    "кровные",
    "приемный",
    "приемная",
    "приемные",
}
FIELD = re.compile(rf"([А-Яа-яЁё ]+?){SEP}({GROUP})")
SURNAME = re.compile(
    rf"({NAME}) *,? *\(?(?i:(в девичестве|урожденная|урождённая|девичья фамилия|в замужестве|фамилия после брака)) *[:—–-]? *({WORD})\)?"
)
DIRECT = re.compile(
    rf"({NAME}) *[—–-] +((?:биологическ(?:ий|ая)|при[её]мн(?:ый|ая)) +)?(отец|мать|сын|дочь|родители|дети) +({GROUP})"
)
BIRTH = re.compile(rf"У ({GROUP}) родил(?:ись|ся|ась) (?:(?:дети|сын|дочь) *:? *)?({GROUP})")
LIST = re.compile(rf"({GROUP})[,.] +(?i:(его|её|ее|их) ([а-яё ]+?)){SEP}({GROUP})")
ADOPT = re.compile(rf"({GROUP}) (?:усыновил|удочерил)[аи]? ({GROUP})")
INVERSE = re.compile(rf"({NAME}) (?:был[а]? )?(?:удочерена|усыновл[её]н) ({GROUP})")


@lru_cache(maxsize=4096)
def given(word, case=None):
    try:
        return any(
            "Name" in p.tag and p.is_known and (case is None or p.tag.case == case)
            for p in _russian_morphology().parse(word)
        )
    except ImportError:
        return False


@lru_cache(maxsize=4096)
def possessive_owner(word, possessive):
    """An explicit singular antecedent must agree with the possessive.

    This is only a local evidence check, not an identity merge. An ambiguous
    dictionary reading (e.g. Sasha) cannot certify a new relation.
    """
    expected = {"его": "masc", "ее": "femn"}.get(folded(possessive))
    if expected is None:
        return False
    from genealogy_extraction.semantic_v4 import identity_key

    try:
        analyzer = _russian_morphology()
        first = identity_key(word)[0]
        readings = [p for p in analyzer.parse(first) if p.is_known and "Name" in p.tag]
        nominative = [p for p in readings if p.tag.case == "nomn"]
        genders = {p.tag.gender for p in nominative or readings}
        # A confidently parsed patronymic can disambiguate a unisex given name.
        patronymics = {
            p.tag.gender
            for item in word.split()[1:]
            for p in analyzer.parse(item)
            if p.is_known and "Patr" in p.tag and p.tag.gender
        }
        if len(patronymics) == 1:
            if genders == {None}:
                genders = patronymics
            else:
                genders &= patronymics
    except (ImportError, IndexError):
        return False
    return genders == {expected}


def surname(value):
    try:
        return any("Surn" in p.tag and p.is_known for p in _russian_morphology().parse(value))
    except ImportError:
        return False


def role(label):
    words = folded(label.strip()).split()
    if len(words) == 1 and words[0] in CHILD:
        return "child"
    if (
        not words
        or words[-1] not in ADULT
        or len(words) > 2
        or len(words) == 2
        and words[0] not in QUAL
    ):
        return None
    if words[0].startswith(("усынов", "прием")):
        return "adoptive_parent"
    return "biological_parent" if len(words) == 2 else "parent"


def assertions(raw):
    # A possessive following a single explicit antecedent forms one unit.
    pieces = list(re.finditer(r"[^.!?;\r\n]+", raw))
    for i, m in enumerate(pieces):
        # Do not silently remove the interrogative operator from a claim.
        if raw[m.end() : m.end() + 1] == "?":
            continue
        yield m.start(), m[0]
        if i and re.match(r" *(?:Его|Её|Ее|Их) ", m[0]):
            prev = pieces[i - 1]
            if raw[prev.end() : m.start()] == ".":
                yield (
                    prev.start(),
                    raw[prev.start() : m.end()],
                )


def frames(raw):
    """Yield complete groups with offsets in raw. Never carry a field into another row."""
    lines = list(re.finditer(r"[^\r\n]+", raw))
    for i, line in enumerate(lines):
        for sep in ("|", "\t", ";"):
            labels = line[0].strip(" |").split(sep)
            if len(labels) < 2 or not all(map(role, labels)):
                continue
            for j in range(i + 1, min(len(lines), i + 33)):
                data = lines[j]
                body = data[0].strip("|") if sep == "|" else data[0]
                cells = list(re.finditer("[^" + sep + "]+", body))
                if (
                    len(cells) != len(labels)
                    or len(body.split(sep)) != len(labels)
                    or sep * 2 in data[0]
                    or data[0].strip().startswith(sep)
                    and sep != "|"
                ):
                    break
                slots = []
                for label, cell in zip(labels, cells, strict=True):
                    value = cell[0].strip()
                    if not re.fullmatch(GROUP, value):
                        break
                    slots.append(
                        (
                            label,
                            value,
                            data.start()
                            + len(data[0])
                            - len(data[0].lstrip("|"))
                            + cell.start()
                            + cell[0].index(value),
                        )
                    )
                else:
                    yield line.start(), data.end(), slots
                    continue
                break
    # Consecutive field runs, terminated by any other assertion.
    fields = []
    start = end = 0
    for part in [*re.finditer(r"[^.;\r\n]+", raw), None]:
        val = part[0].strip() if part else ""
        field = FIELD.fullmatch(val)
        if field and role(field[1]):
            if not fields:
                start = part.start()
            end = part.end()
            fields.append((field[1], field[2], part.start() + part[0].index(val) + field.start(2)))
            continue
        if fields:
            if not any(folded(label) in {"сын", "дочь"} for label, _, _ in fields):
                yield start, end, fields
            fields = []
    for begin, part in assertions(raw):
        val = part.strip()
        if not val:
            continue
        s = begin + part.index(val)
        e = s + len(val)
        if m := LIST.fullmatch(val):
            label = role(m[3])
            if (
                not label
                or (folded(m[2]) == "их") != bool(re.search(",| и ", m[1]))
                or (folded(m[2]) == "их" and label != "child")
                or (folded(m[2]) != "их" and not possessive_owner(m[1], m[2]))
            ):
                continue
            yield (
                s,
                e,
                [
                    ("родители" if label == "child" else "дети", m[1], s),
                    (m[3], m[4], s + m.start(4)),
                ],
            )
        elif m := DIRECT.fullmatch(val):
            label = (m[2] or "") + m[3]
            if not role(label) or not all(
                given(t[0].split()[0], "gent") for t in re.finditer(NAME, m[4])
            ):
                continue
            yield (
                s,
                e,
                [
                    (label, m[1], s),
                    ("родители" if role(label) == "child" else "дети", m[4], s + m.start(4)),
                ],
            )
        elif m := SURNAME.fullmatch(val):
            kind = (
                "married_surname"
                if folded(m[2]) in {"в замужестве", "фамилия после брака"}
                else "maiden_surname"
            )
            yield s, e, [("owner", m[1], s), (kind, m[3], s + m.start(3))]
        else:
            for pattern, left, right in (
                (BIRTH, "родители", "дети"),
                (ADOPT, "усыновители", "дети"),
                (INVERSE, "дети", "усыновители"),
            ):
                if m := pattern.fullmatch(val):
                    if pattern == ADOPT and not all(
                        given(t[0].split()[0], "accs") for t in re.finditer(NAME, m[2])
                    ):
                        break
                    if pattern == INVERSE and not all(
                        given(t[0].split()[0], "ablt") for t in re.finditer(NAME, m[2])
                    ):
                        break
                    yield s, e, [(left, m[1], s + m.start(1)), (right, m[2], s + m.start(2))]
                    break


def probes(raw):
    """Give discovery its own address space, independent of the field grammar."""
    for unit in re.finditer(r"[^.!?;|\t\r\n]+", raw):
        if not CUE.search(folded(unit[0])) or ":" in unit[0]:
            continue
        for match in re.finditer(rf"(?<![\w-]){NAME}(?![\w-])", unit[0]):
            if given(match[0].split()[0]) and len(match[0]) <= 200:
                yield unit.start() + match.start(), match[0]


def neural_probes(raw):
    """Occurrence addresses are independent of any relationship keyword.

    Find all dictionary-known given names and attach at most two contiguous
    surname/patronymic tokens. Never invent or merge a person. Fields, tables,
    uncommon names already detected by the older tokenizer remain available.
    """
    try:
        analyzer = _russian_morphology()
    except ImportError:
        return
    tokens = list(re.finditer(WORD, raw))
    consumed = 0
    for i, token in enumerate(tokens):
        if token.start() < consumed or not given(token[0]):
            continue
        end = token.end()
        for later in tokens[i + 1 : i + 3]:
            if not re.fullmatch(r" +", raw[end : later.start()]):
                break
            readings = [p for p in analyzer.parse(later[0]) if p.is_known]
            if not any("Surn" in p.tag or "Patr" in p.tag for p in readings):
                break
            if any("Name" in p.tag for p in readings) and not any(
                "Patr" in p.tag for p in readings
            ):
                break  # do not swallow the next independently plausible person
            end = later.end()
        consumed = end
        yield token.start(), raw[token.start() : end]


def index(source, rec, counter):
    original = {(m.start, m.end): m for m in rec.mentions}
    bank = {}
    rows = []
    for lo, hi, slots in frames(source[rec.start : rec.end]):
        if hi - lo > 3000 or len(slots) > 3 or len(slots) < 2:
            continue
        s, e = rec.start + lo, rec.start + hi
        groups = []
        for label, value, offset in slots:
            if label.endswith("_surname"):
                if (
                    groups
                    and groups[0][1]
                    and surname(value)
                    and folded(value) != folded(groups[0][1][0].name)
                ):
                    rows.append((label, groups[0][1][0].ref, None, value, s, e))
                break
            people = []
            for token in re.finditer(NAME, value):
                a = rec.start + offset + token.start()
                b = a + len(token[0])
                if (
                    source[a:b] != token[0]
                    or wire_name(token[0]) is None
                    or any(i < b and a < j for i, j in rec.invalid_names)
                ):
                    break
                person = original.get((a, b)) or bank.get((a, b))
                if not person:
                    if not given(token[0].split()[0]) or any(i < b and a < j for i, j in original):
                        break
                    counter += 1
                    person = bank[a, b] = Mention(f"P{counter:02}", token[0], a, b)
                people.append(person)
            else:
                if len(people) > 1 and folded(label).split()[-1] not in {
                    "родители",
                    "дети",
                    "сыновья",
                    "дочери",
                    "усыновители",
                }:
                    break
                groups.append((role(label), people))
                continue
            break
        else:
            children = [p for k, ps in groups if k == "child" for p in ps]
            adults = [(k, p) for k, ps in groups if k and k != "child" for p in ps]
            labels = [folded(label).split()[-1] for label, _, _ in slots]
            names = [folded(p.name) for _, ps in groups for p in ps]
            if (
                not 1 <= len(adults) <= 2
                or sum(k == "child" for k, _ in groups) != 1
                or len(set(labels)) != len(labels)
                or len(set(names)) != len(names)
                or len({k for k, _ in adults}) != 1
            ):
                continue
            for kind, adult in adults:
                rows.extend((kind, adult.ref, c.ref, None, s, e) for c in children)
    discover = neural_probes if rec.revision >= 8 else probes
    for offset, name in discover(source[rec.start : rec.end]):
        a = rec.start + offset
        b = a + len(name)
        if any(i < b and a < j for i, j in (*original, *bank, *rec.invalid_names)):
            continue
        if wire_name(name) is None:
            if (a, b) not in rec.invalid_names:
                rec.invalid_names.append((a, b))
            continue
        counter += 1
        bank[a, b] = Mention(f"P{counter:02}", name, a, b)
    rec.supplemental = frozenset(m.ref for m in bank.values())
    rec.mentions = sorted([*rec.mentions, *bank.values()], key=lambda m: m.start)
    # Preserve a pre-existing quote (including its punctuation) and its A order.
    known = {r[:4] for r in rec.review_bindings}
    for row in rows:
        if row[:4] not in known:
            known.add(row[:4])
            rec.review_bindings += (row,)
    return counter
