"""Bind Semantic candidates to explicit events and mentions in narrative source text."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from time import perf_counter

from genealogy_extraction.evidence_values import NAME_TOKEN, name_key, temporal_evidence

PARAGRAPHS = re.compile(r"\r?\n[ \t]*\r?\n")
SENTENCE_END = re.compile(r"(?<!\b[А-ЯЁA-Z])[.!?](?=\s|$)")
QUESTION = re.compile(
    r"\?|(?iu:\b(?:не|возможно|вероятно|предположительно|якобы|сомнительно|будто|если|ли|по слухам|"
    r"при[её]мн\w*|неродн\w*|усынов\w*|удочер\w*)\b)"
)
PLACE = re.compile(
    r"\b(?i:въ?|во)\s+(?:(?:соседнем|соседней)\s+)?"
    r"(?P<place>(?:(?:деревне|селе|городе|станице|пос[её]лке|д\.|с\.|г\.)\s+)?"
    r"[А-ЯЁ][а-яё-]*(?:[ \t]+[А-ЯЁ][а-яё-]*){0,3})[ \t]*"
)
PLACE_TYPE = re.compile(
    r"^(?:село|селе|город|городе|деревня|деревне|станица|станице|"
    r"поселок|поселке|с\.|г\.|д\.)\s+"
)
BORN = r"род(?:ил(?:ся|ась|ись)|ивш(?:ийся|аяся|ейся|егося|емуся|имся|иеся|ихся))"
NAME = r"@(\d+)@"
DATE = r"%(\d+)%"
CHILD = r"(?:сын|дочь|ребенок)"
MARRY = (
    r"(?:вступил[аи]? в брак с|женил(?:ся|ась) на|"
    r"вышла замуж за|состоял[аи]? в браке с|женат на|замужем за)"
)
FAMILY_LIST = re.compile(
    rf"(?:^|[;]\s*)у {NAME}(?: и {NAME})? "
    r"(?:был[оиа]?\s+)?(?:\w+ )?(?:детей|дети|сын|дочь)\s*:\s*(.+)"
)
CHILDREN = re.compile(r"^(?:их дети|их дети были|у них были дети)\s*:\s*(.+)")
CHILD_OF = re.compile(rf"{NAME}\s*,?\s+{CHILD}\s+{NAME}(?:\s+и\s+{NAME})?(?=,|[.;]|$)")
DIRECT_PARENT = re.compile(
    rf"{NAME}\s+(?:[—–-]\s+|(?:является|был[а]?)\s+)"
    rf"(?:отец|мать|родитель|отцом|матерью|родителем)\s+{NAME}"
)
PRONOUN_PARENT = re.compile(
    rf"^(?:его|ее)\s+(?:отцом|матерью|родителем|отец|мать|родитель)\s+"
    rf"(?:был[а]?|[—–-])\s+{NAME}"
)
SECOND_PARENT = re.compile(rf",\s+а\s+(?:отцом|матерью|родителем)\s+[—–-]\s+{NAME}")
COUPLE_CHILD = re.compile(
    rf"^(?:их\s+{CHILD}\s+{NAME}\s+{BORN}|"
    rf"у (?:супругов|них)\s+{BORN}\s+{CHILD}\s+{NAME})"
)
SURNAME = re.compile(
    rf"{NAME}\s+(?:принял[а]? фамилию|сменил[а]? фамилию на|"
    r"после (?:брака|замужества|свадьбы)\s+носил[а]? фамилию)\s+([а-яё-]+)"
)
SURNAME_PREFIX = re.compile(
    rf"^(?:после (?:брака|замужества|свадьбы)|в браке)\s+"
    rf"{NAME}\s+носил[а]? фамилию\s+([а-яё-]+)"
)
BECAME = re.compile(r"\b(?:и )?стал[а]?\s+([А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ][а-яё-]+){1,2})")
SHORT_ALIAS = re.compile(
    r"\s*(?:\((?:в семье |дома )?([А-ЯЁ][а-яё-]+)\)|"
    r",\s*(?:в семье звали|по прозвищу)\s+([А-ЯЁ][а-яё-]+))"
)
NAMESAKE = re.compile(r"\b(?:друг(?:ой|ая)|т[её]зка|однофамилец|однофамилица)\s+$", re.I)
BIRTH_FORMS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"(?P<date>{DATE})\s+(?P<event>{BORN})\s+(?:(?:другой|другая|{CHILD})\s+)?(?P<name>{NAME})",
        rf"(?P<name>{NAME})\s+(?:в\s+)?(?P<date>{DATE})\s+(?P<event>{BORN})",
        rf"(?P<name>{NAME})[\s,(]+(?P<event>{BORN})\s+(?:в\s+)?(?P<date>{DATE})",
        rf"(?P<event>{BORN})\s+{CHILD}\s+(?P<name>{NAME}),\s*(?P<date>{DATE})",
    )
)
WEDDING = re.compile(
    rf"^(?:(?:в\s+)?(?P<first_date>{DATE})\s+)?(?P<subject>{NAME}|он|она)"
    rf"(?:,\s*{CHILD}\s+{NAME}(?:\s+и\s+{NAME})?\s*,)?"
    rf"\s+(?:(?:в\s+)?(?P<date>{DATE})\s+)?{MARRY}\s+(?P<other>{NAME})"
)
JOINT_WEDDING = re.compile(
    rf"^(?:(?P<first_date>{DATE})\s+)?(?P<subject>{NAME})\s+и\s+(?P<other>{NAME})"
    rf"\s+(?:(?P<date>{DATE})\s+)?(?:поженились|вступили в брак)\b"
)


@dataclass(frozen=True)
class Occurrence:
    start: int
    end: int
    candidates: frozenset[int]
    complete: frozenset[int]


@dataclass(frozen=True)
class Proof:
    subject: int
    predicate: str
    value: str | None
    start: int
    end: int
    raw: str | None = None
    related: int | None = None

    @property
    def key(self):
        return self.subject, self.predicate, self.related, self.value


@dataclass(frozen=True)
class Candidate:
    identifier: int
    name: str
    born: str | None
    place: str | None


def paragraphs(text, start, end):
    cursor = start
    for boundary in PARAGRAPHS.finditer(text, start, end):
        if text[cursor : boundary.start()].strip():
            yield cursor, boundary.start()
        cursor = boundary.end()
    if text[cursor:end].strip():
        yield cursor, end


def sentences(text, start, end):
    cursor = start
    for boundary in SENTENCE_END.finditer(text, start, end):
        token = re.search(
            r"\b[а-яё]{1,3}\.$", text[max(cursor, boundary.end() - 6) : boundary.end()], re.I
        )
        if token and token[0].lower() in {"г.", "д.", "с.", "дер.", "пос.", "ок."}:
            continue
        if text[cursor : boundary.end()].strip():
            yield cursor, boundary.end()
        cursor = boundary.end()
    if text[cursor:end].strip():
        yield cursor, end


@lru_cache(maxsize=4096)
def forms(word):
    """Conservative lookup forms for names. Matching a form cannot establish identity."""
    word = name_key(word)
    if not word or word.endswith("."):
        return {word}
    for ending, variants in (
        ("ая", ("ой", "ую", "ою")),
        ("яя", ("ей", "юю", "ею")),
        ("ий", ("ия", "ию", "ием", "ии", "его", "ему", "им", "ем")),
        ("ый", ("ого", "ому", "ым", "ом")),
        ("ов", ("ова", "ову", "овым", "ове")),
        ("ев", ("ева", "еву", "евым", "еве")),
        ("ин", ("ина", "ину", "иным", "ине")),
        ("й", ("я", "ю", "ем", "е")),
        ("ья", ("ьи", "ье", "ью", "ьей")),
        ("ия", ("ии", "ию", "ией")),
        ("я", ("и", "е", "ю", "ей")),
        ("ова", ("овой", "ову", "овою", "ове", "овы", "ови")),
        ("ева", ("евой", "еву", "евою", "еве", "евы", "еви")),
        ("ина", ("иной", "ину", "иною", "ине", "ины", "ини")),
        ("а", ("ы", "и", "е", "у", "ой", "ою")),
        ("ь", ("я", "ю", "ем", "е")),
    ):
        if word.endswith(ending):
            stem = word.removesuffix(ending)
            return {word, *(stem + variant for variant in variants)}
    stem = {"павел": "павл", "петр": "петр", "лев": "льв"}.get(word, word)
    return {word, *(stem + ending for ending in ("а", "у", "ом", "е"))}


def name_patterns(candidates, *, alias=False):
    lookup = defaultdict(set)
    for person in candidates:
        words = tuple(name_key(token[0]) for token in NAME_TOKEN.finditer(person.name))
        for size in range(1, len(words) + 1):
            lookup[words[:size]].add((person.identifier, size == len(words) and not alias))
        if len(words) > 1:
            initials = tuple(word[0] + "." for word in words[:-1])
            for variant in (initials + words[-1:], words[-1:] + initials):
                lookup[variant].add((person.identifier, False))
    by_first = defaultdict(list)
    for words, owners in lookup.items():
        for variant in forms(words[0]):
            by_first[variant].append((words, owners))
    return by_first


def occurrences(text, start, end, lookup):
    words = list(NAME_TOKEN.finditer(text, start, end))
    keys = [name_key(word[0]) for word in words]
    used_until = start
    for index, word in enumerate(words):
        if word.start() < used_until or not word[0][0].isupper():
            continue
        matches = defaultdict(set)
        for parts, owners in lookup[keys[index]]:
            size = len(parts)
            tokens = words[index : index + size]
            if len(tokens) != size or any(
                not text[left.end() : right.start()].isspace()
                and not (left[0].endswith(".") and left.end() == right.start())
                for left, right in zip(tokens, tokens[1:], strict=False)
            ):
                continue
            if tokens and index + size < len(words):
                following = words[index + size]
                if (
                    following[0][0].isupper()
                    and text[tokens[-1].end() : following.start()].isspace()
                ):
                    continue
            if all(
                key in forms(part)
                for key, part in zip(keys[index : index + size], parts, strict=True)
            ):
                matches[tokens[-1].end()].update(owners)
        if matches:
            used_until = max(matches)
            owners = matches[used_until]
            complete = frozenset(code for code, full in owners if full)
            yield Occurrence(
                word.start(), used_until, frozenset(code for code, _ in owners), complete
            )


def place_key(value):
    return PLACE_TYPE.sub("", name_key(value))


def supported_place(actual, proposed):
    source, target = place_key(actual).split(), place_key(proposed).split()
    if len(source) != len(target):
        return False
    return all(raw in forms(norm) for raw, norm in zip(source, target, strict=True))


def tag(index, kind):
    return f"{kind}{index}{kind}"


@dataclass
class Sentence:
    start: int
    end: int
    raw: str
    text: str
    names: list[Occurrence]
    dates: list[tuple]

    @classmethod
    def read(cls, raw, start, end, names, dates):
        replacements = [
            (item.start - start, item.end - start, tag(index, "@"))
            for index, item in enumerate(names)
        ] + [(low, high, tag(index, "%")) for index, (low, high, _) in enumerate(dates)]
        marked = raw
        for low, high, replacement in sorted(replacements, reverse=True):
            marked = marked[:low] + replacement + marked[high:]
        return cls(
            start, end, raw, " ".join(marked.casefold().replace("ё", "е").split()), names, dates
        )

    def births(self):
        emitted = set()
        for pattern in BIRTH_FORMS:
            for match in pattern.finditer(self.text):
                date = int(match["date"][1:-1])
                name = int(match["name"][1:-1])
                if (name, date) in emitted:
                    continue
                emitted.add((name, date))
                low, high, value = self.dates[date]
                place = None
                if match.span()[0] == 0 or self.text[match.start() :].startswith("%"):
                    places = [m for m in PLACE.finditer(self.raw[:low]) if m.end() == low]
                    if len(places) == 1:
                        place = places[0]["place"]
                suffix = PLACE.match(
                    self.raw, high + len(self.raw[high:]) - len(self.raw[high:].lstrip())
                )
                if suffix:
                    place = suffix["place"]
                main = match.start() == 0 or bool(place and "@" not in self.text[: match.start()])
                event = match["event"]
                gender = {"родился": "male", "родилась": "female"}.get(event) if main else None
                yield name, value, place, gender


def unique(options):
    return next(iter(options)) if len(options) == 1 else None


class Grounding:
    def __init__(self, request, response, start, end, check_cancelled):
        self.text = request.text
        self.people = {row[0]: Candidate(*row) for row in response.people}
        self.surname_candidates = response.surname_changes
        self.proofs = defaultdict(list)
        self.anchors = {}
        self.repeated = defaultdict(list)
        self.observations = defaultdict(set)
        self.observed = set()
        self.ambiguous = set()
        self.birth_occurrences = defaultdict(dict)
        self.namesakes = set()
        self.aliases = {}
        self.cores = defaultdict(set)
        self.normalization_seconds = 0.0
        self.normalized_dates = self.exact_dates = 0
        started = perf_counter()
        lookup = name_patterns(self.people.values())
        self.identity_seconds = perf_counter() - started
        for low, high in paragraphs(self.text, start, end):
            couple = recent = None
            for a, b in sentences(self.text, low, high):
                check_cancelled()
                sentence = self.sentence(a, b, lookup)
                couples, born = self.read(sentence, couple, recent, lookup)
                recent = born
                couple = couples
        for code, options in self.repeated.items():
            if len(self.birth_occurrences[code]) > 1 or (
                code in self.namesakes and len({anchor.start for anchor in options}) > 1
            ):
                self.ambiguous.add(code)
                self.anchors.pop(code, None)
            else:
                self.anchors.setdefault(code, options[0])
        owners = defaultdict(list)
        for code, anchor in self.anchors.items():
            owners[anchor.start, anchor.end].append(code)
        for identities in owners.values():
            if len(identities) > 1:
                self.ambiguous.update(identities)
                for code in identities:
                    self.anchors.pop(code)
        for key in list(self.proofs):
            self.proofs[key] = sorted(
                set(self.proofs[key]), key=lambda proof: (proof.end - proof.start, proof.start)
            )

    def sentence(self, start, end, lookup):
        raw = self.text[start:end]
        began = perf_counter()
        names = list(occurrences(self.text, start, end, lookup))
        self.identity_seconds += perf_counter() - began
        began = perf_counter()
        dates = list(temporal_evidence(raw))
        self.normalized_dates += len(dates)
        self.exact_dates += sum(value.precision == "exact" for _, _, value in dates)
        self.normalization_seconds += perf_counter() - began
        return Sentence.read(raw, start, end, names, dates)

    def add(self, code, predicate, value, s, *, start=None, raw=None, related=None):
        start = s.start if start is None else start
        start = min(start, *(self.aliases.get(item, start) for item in (code, related)))
        proof = Proof(code, predicate, value, start, s.end, raw, related)
        self.proofs[proof.key].append(proof)

    def remember(self, code, occurrence, *, birth=False):
        if code in occurrence.complete:
            self.repeated[code].append(occurrence)
            if birth:
                self.anchors.setdefault(code, occurrence)

    def add_alias(self, code, name, start, lookup):
        if name_key(name) == name_key(self.people[code].name):
            return
        self.aliases.setdefault(code, start)
        person = replace(self.people[code], name=name)
        for word, options in name_patterns([person], alias=True).items():
            lookup[word].extend(options)

    def read(self, s, couple, recent, lookup):
        uncertain = bool(QUESTION.search(s.raw))
        bindings = {}
        births = []
        for occurrence in s.names:
            self.observed.update(occurrence.candidates)
            for code in occurrence.candidates:
                self.observations[code].add((occurrence.start, occurrence.end))
            if (code := unique(occurrence.complete)) is not None and NAMESAKE.search(
                self.text[s.start : occurrence.start]
            ):
                self.namesakes.add(code)
        for name, value, place, gender in s.births():
            occurrence = s.names[name]
            options = occurrence.candidates
            if len(options) > 1 and not uncertain:
                options = {
                    code
                    for code in options
                    if (
                        value.precision == "exact"
                        and self.people[code].born == value.value
                        or (
                            place
                            and self.people[code].place
                            and supported_place(place, self.people[code].place)
                        )
                    )
                }
            if (code := unique(options)) is None or uncertain:
                continue
            bindings[name] = code
            self.remember(code, occurrence, birth=True)
            if value.precision == "exact":
                self.birth_occurrences[code][value.value] = occurrence
                self.add(code, "birth_date", value.value, s, raw=value.original)
            if place:
                proposed = self.people[code].place
                normalized = (
                    PLACE_TYPE.sub("", proposed)
                    if proposed and supported_place(place, proposed)
                    else place_key(place)
                )
                self.add(code, "birth_place", normalized, s, raw=place)
            if gender:
                births.append((code, s.start, gender))

        def resolve(ref, pool=None):
            index = int(ref.strip("@"))
            if index in bindings:
                code = bindings[index]
                return code if pool is None or code in pool else None
            occurrence = s.names[index]
            options = occurrence.candidates if pool is None else occurrence.candidates & pool
            return unique(options)

        for index, occurrence in enumerate(s.names):
            if (code := resolve(str(index))) is not None:
                self.remember(code, occurrence)
                if (
                    not uncertain
                    and code in occurrence.complete
                    and (match := SHORT_ALIAS.match(s.raw, occurrence.end - s.start))
                ):
                    self.add_alias(code, match[1] or match[2], s.start, lookup)

        if uncertain:
            return None, None
        if match := CHILD_OF.search(s.text):
            child, *parents = match.groups()
            adults = [resolve(ref) for ref in parents if ref]
            parent_set = set(adults)
            child_id = resolve(child)
            if child_id is None and None not in parent_set:
                options = {
                    code
                    for code in s.names[int(child)].candidates
                    if parent_set <= self.cores[code]
                }
                child_id = unique(options)
                if child_id is not None:
                    bindings[int(child)] = child_id
            self.parents(child_id, adults, s)

        if match := DIRECT_PARENT.search(s.text):
            self.parents(resolve(match[2]), [resolve(match[1])], s)

        if (
            recent
            and (match := PRONOUN_PARENT.match(s.text))
            and (s.text.startswith("его ") == (recent[2] == "male"))
        ):
            other = SECOND_PARENT.search(s.text, match.end())
            self.parents(
                recent[0],
                [resolve(match[1]), *([resolve(other[1])] if other else [])],
                s,
                start=recent[1],
            )

        if match := FAMILY_LIST.search(s.text):
            self.children(match[3], [resolve(ref) for ref in match.groups()[:2] if ref], s, resolve)
        if couple and (match := CHILDREN.match(s.text)):
            self.children(match[1], couple[0], s, resolve, start=couple[1])
        if couple and (match := COUPLE_CHILD.match(s.text)):
            self.parents(resolve(match[1] or match[2]), couple[0], s, start=couple[1])

        wedding = WEDDING.match(s.text) or JOINT_WEDDING.match(s.text)
        if wedding:
            subject = wedding["subject"]
            left = resolve(subject) if subject.startswith("@") else None
            if recent and subject in {"он", "она"} and (subject == "он") == (recent[2] == "male"):
                left = recent[0]
            right = resolve(wedding["other"])
            if left is not None and right is not None and left != right:
                start = s.start if subject.startswith("@") else recent[1]
                first, second = sorted((left, right))
                self.add(first, "spouse", None, s, start=start, related=second)
                if date := wedding["first_date"] or wedding["date"]:
                    value = s.dates[int(date[1:-1])][2]
                    if value.precision == "exact":
                        self.add(
                            first,
                            "marriage_date",
                            value.value,
                            s,
                            start=start,
                            raw=value.original,
                            related=second,
                        )
                couple = ((left, right), start)
            else:
                couple = None
        surname = SURNAME.search(s.text) or SURNAME_PREFIX.match(s.text)
        if match := surname:
            code = resolve(match[1], set(couple[0]) if couple else None)
            if code is not None and (raw := self.source_surname(s, match[2], int(match[1]))):
                self.add(code, "married_surname", raw, s, raw=raw)
                prior = self.people[code].name.rsplit(" ", 1)[0]
                self.add_alias(code, f"{prior} {raw}", s.start, lookup)
        # A full changed name must agree with the given name and patronymic of exactly one spouse.
        if wedding and couple and (match := BECAME.search(s.raw)):
            parts = match[1].split()
            options = [
                code
                for code in couple[0]
                if len(self.people[code].name.split()) == len(parts)
                and all(
                    name_key(actual) in forms(expected)
                    for actual, expected in zip(
                        parts[:-1], self.people[code].name.split()[:-1], strict=True
                    )
                )
            ]
            if (code := unique(options)) is not None and (proof := self.surname(code, parts[-1])):
                self.add(code, "married_surname", proof, s, raw=parts[-1])
                prior = self.people[code].name.rsplit(" ", 1)[0]
                self.add_alias(code, f"{prior} {proof}", s.start, lookup)
        elif not wedding and not (surname or CHILDREN.match(s.text) or COUPLE_CHILD.match(s.text)):
            couple = None
        return couple, unique(set(births))

    def surname(self, code, actual):
        return unique(
            {
                surname
                for person, surname in self.surname_candidates
                if person == code and name_key(actual) in forms(surname)
            }
        )

    @staticmethod
    def source_surname(sentence, word, index):
        start = sentence.names[index].end - sentence.start
        matches = re.findall(
            r"(?iu)\b" + re.escape(word).replace("е", "[её]") + r"\b", sentence.raw[start:]
        )
        return matches[0] if len(matches) == 1 else None

    def children(self, tail, adults, s, resolve, *, start=None):
        for clause in re.split(r";|,\s*и\s+", tail):
            if match := re.match(rf"\s*(?:и\s+)?{NAME}", clause):
                self.parents(resolve(match[1]), adults, s, start=start)

    def parents(self, code, adults, sentence, *, start=None):
        if code is None or None in adults or not adults or code in adults:
            return
        for adult in adults:
            self.add(code, "parent", None, sentence, start=start, related=adult)
            self.cores[code].add(adult)
