"""Bind Semantic candidates to explicit events and mentions in narrative source text."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from time import perf_counter

from genealogy_extraction.evidence_values import NAME_TOKEN, name_key, temporal_evidence

PARAGRAPHS = re.compile(r"\r?\n[ \t]*\r?\n")
SENTENCE_END = re.compile(r"(?<!\b[А-ЯЁA-Z])[.!?](?=\s|$)")
DENIAL = re.compile(
    r"\b(?:не|нет|никогда|неверн\w*|неправд\w*|ложн\w*|ложь|ошибочн\w*|ошибочен|"
    r"опроверг\w*|отрицал\w*|отрицает|исключено|неподтвержд[её]н\w*|отсутству\w*)\b",
    re.I,
)
UNCERTAINTY = re.compile(
    r"""[?«»"“”„]|\b(?:возможно|вероятно|предполож\w*|якобы|сомн\w*|будто|вроде|версия|возможн\w*|по преданию|кажется|если|ли|"""
    r"по слухам|по-видимому|по словам|со слов|по версии|считается|считалось|считался|считалась|"
    r"может быть|мог[л]?[аи]? быть|неясно|сведения расходятся|"
    r"утверждал[аи]?|говорил[аи]?|при[её]мн\w*|неродн\w*|усынов\w*|удочер\w*)\b",
    re.I,
)
PATRONYMIC = re.compile(
    r"(?:[ое]вич(?:[аеиуя]|ем|ом)?|ичн(?:а|ы|е|у|ой)|[ое]вн(?:а|ы|е|у|ой)|"
    r"иничн(?:а|ы|е|у|ой))$"
)
SURNAME_END = re.compile(
    r"(?:ов|ев|ин|ын)(?:а|у|е|ым|ой|ом|ы)?$|(?:ск|цк)(?:ий|ая|ого|ой|ому|ую|им|их)$"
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
    r"(?:был[оиа]?\s+)?(?:(?P<count>один|одна|двое|два|две|трое|три|четверо|четыре)\s+)?"
    r"(?P<role>детей|дети|сын|дочь)\s*:\s*(?P<children>.+)"
)

LIST_LIMITS = {
    "один": 1,
    "одна": 1,
    "двое": 2,
    "два": 2,
    "две": 2,
    "трое": 3,
    "три": 3,
    "четверо": 4,
    "четыре": 4,
}
MAIDEN = re.compile(r"\s*\((?:в девичестве|урожд[её]нная)\s+([А-ЯЁ][а-яё-]+)\)")
CHILD_OF = re.compile(rf"{NAME}\s*(?:[,—–-]\s+|\s+){CHILD}\s+{NAME}(?:\s+и\s+{NAME})?(?=,|[.;]|$)")
DIRECT_PARENT = re.compile(
    rf"{NAME}\s+(?:[—–-]\s+|(?:является|был[а]?)\s+)"
    rf"(?:отец|мать|родитель|отцом|матерью|родителем)\s+{NAME}"
)
PRONOUN_PARENT = re.compile(
    rf"^(?:его|ее)\s+(?:отцом|матерью|родителем|отец|мать|родитель)\s+"
    rf"(?:был[а]?|[—–-])\s+{NAME}"
)
SECOND_PARENT = re.compile(rf",\s+а\s+(?:отцом|матерью|родителем)\s+[—–-]\s+{NAME}")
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
    r"\s*(?:\((?:в семье |дома )([А-ЯЁ][а-яё-]+)\)|"
    r",\s*(?:в семье звали|по прозвищу)\s+([А-ЯЁ][а-яё-]+))"
)
NAMESAKE = re.compile(r"\b(?:друг(?:ой|ая)|т[её]зка|однофамилец|однофамилица)\s+$", re.I)
BIRTH_FORMS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"(?P<date>{DATE})\s+(?P<event>{BORN})\s+(?:(?:другой|другая|{CHILD})\s+)?(?P<name>{NAME})",
        rf"(?P<name>{NAME})\s+(?:в\s+)?(?P<date>{DATE})\s+(?P<event>{BORN})",
        rf"(?P<name>{NAME})[\s,(]+(?P<event>{BORN})\s+(?:в\s+)?(?P<date>{DATE})",
        rf"(?P<event>{BORN})\s+(?P<name>{NAME})\s+(?P<date>{DATE})",
        rf"(?P<date>{DATE})\s+(?P<name>{NAME})\s+(?P<event>{BORN})",
        rf"(?P<event>{BORN})\s+{CHILD}\s+(?P<name>{NAME}),\s*(?P<date>{DATE})",
    )
)
WEDDING = re.compile(
    rf"^(?:в [^@%.,;]+ записи )?(?:(?:в\s+)?(?P<first_date>{DATE})\s+)?(?P<subject>{NAME}|он|она)"
    rf"(?:,\s*{CHILD}\s+{NAME}(?:\s+и\s+{NAME})?\s*,)?"
    rf"\s+(?:(?:в\s+)?(?P<date>{DATE})\s+)?{MARRY}\s+(?:(?:женщиной|мужчиной) по имени )?(?P<other>{NAME})(?:\s+(?P<after>{DATE})(?=[.!]?$))?"
)
JOINT = r"(?:поженились|обвенчались|вступили в брак|заключили брак|зарегистрировали брак)"
JOINT_WEDDING = re.compile(
    rf"^(?:(?P<first_date>{DATE})\s+)?(?P<subject>{NAME})\s+и\s+(?P<other>{NAME})"
    rf"\s+(?:(?P<date>{DATE})\s+)?{JOINT}\b(?:\s+(?P<after>{DATE}))?[.!]?$"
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


def record_name_forms(word):
    base = forms(word)
    if word.endswith("вич"):
        return base | {word + "ем"}
    return base


def name_patterns(candidates, *, alias=False, variants=forms):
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
        for variant in variants(words[0]):
            by_first[variant].append((words, owners))
    return by_first


def occurrences(text, start, end, lookup, variants=forms):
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
                key in variants(part)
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


def source_name_inventory(text, start, end):
    """Recognize competing source names even if the Extractor omitted them."""
    names = set()
    tokens = list(NAME_TOKEN.finditer(text, start, end))
    for index, first in enumerate(tokens[:-1]):
        if not first[0][0].isupper() or first[0].endswith("."):
            continue
        parts = [name_key(first[0])]
        last = first
        for word in tokens[index + 1 : index + 3]:
            if not word[0][0].isupper() or not text[last.end() : word.start()].isspace():
                break
            parts.append(name_key(word[0]))
            last = word
        if len(parts) == 3 and PATRONYMIC.search(parts[1]):
            names.add(tuple(parts))
        elif len(parts) == 2 and SURNAME_END.search(parts[1]) and not PATRONYMIC.search(parts[1]):
            names.add(tuple(parts))
    return names


DATED_CHILD = re.compile(
    r"(?:[:;]|,)\s*(?:и\s+)?([А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+)"
    r",\s+родивш(?:ийся|аяся)\s+"
)


DATED_ROLE = re.compile(
    r"\b(?:сын|дочь)\s+([А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+)\s+[—–-]\s+"
)
DATED_PERSON = re.compile(r"\b([А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+)\s+родил(?:ся|ась)\s+")


def missing_people(text, start, end, reserved):
    """Propose dated full names only. Require independent family proofs later."""
    known = {name_key(row[1]) for row in reserved.people}
    ids = {row[0] for row in reserved.people}
    rows = []
    for lo, hi in sentences(text, start, end):
        if DENIAL.search(text, lo, hi) or UNCERTAINTY.search(text, lo, hi):
            continue
        patterns = [DATED_PERSON]
        if re.search(r"\b(?:дети|детей|ребенка|сыновья|дочери)\s*:", text[lo:hi], re.I):
            patterns.append(DATED_CHILD)
        if re.search(r"\bродились\b", text[lo:hi], re.I):
            patterns.append(DATED_ROLE)
        for match in (m for pattern in patterns for m in pattern.finditer(text, lo, hi)):
            name = match[1]
            if (
                len(name) > 200
                or name_key(name) in known
                or (match.re is DATED_PERSON and text.count(name, start, end) < 2)
                or not PATRONYMIC.search(name_key(name.split()[1]))
            ):
                continue
            date = next(iter(temporal_evidence(text[match.end() : hi])), None)
            if not date or date[0] or date[2].precision != "exact":
                continue
            code = next(i for i in range(1, 252) if i not in ids)
            ids.add(code)
            known.add(name_key(name))
            rows.append([code, name, date[2].value, None])
            if len(ids) >= 250:
                break
        if len(ids) >= 250:
            break
    return rows if len(ids) <= 250 else []


@dataclass(frozen=True)
class SourceLexicon:
    names: dict[str, set[tuple[str, ...]]]
    denials: tuple[tuple[int, int], ...]

    @classmethod
    def read(cls, text):
        # Index the first token of all forms tested by competes_with_source,
        # including initials in either order. The index is shared across windows.
        names = defaultdict(set)
        for parts in source_name_inventory(text, 0, len(text)):
            for key in forms(parts[0]) | forms(parts[-1]) | {parts[0][:1] + "."}:
                names[key].add(parts)
        denials = ()
        if DENIAL.search(text):
            denials = tuple(
                (a, b)
                for low, high in paragraphs(text, 0, len(text))
                for a, b in sentences(text, low, high)
                if DENIAL.search(text, a, b)
            )
        return cls(names, denials)


def same_name_form(actual, parts, variants=forms):
    return len(actual) == len(parts) and all(
        a in variants(b) for a, b in zip(actual, parts, strict=True)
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
    certainty: str

    @classmethod
    def read(cls, raw, start, end, names, dates):
        replacements = [
            (item.start - start, item.end - start, tag(index, "@"))
            for index, item in enumerate(names)
        ] + [(low, high, tag(index, "%")) for index, (low, high, _) in enumerate(dates)]
        certainty = (
            "denied"
            if DENIAL.search(raw)
            else "uncertain"
            if UNCERTAINTY.search(raw)
            else "asserted"
        )
        # Literal source syntax must not be interpreted as a generated position token.
        marked = raw.translate(str.maketrans("@%", "＠％"))
        for low, high, replacement in sorted(replacements, reverse=True):
            marked = marked[:low] + replacement + marked[high:]
        marked = " ".join(marked.casefold().replace("ё", "е").split())
        if certainty == "denied":
            # Use this view only to detect statements under explicit negation.
            marked = re.sub(
                r"\bне\s+(?=(?:был|родил|женил|вступил|поженил|обвенчал|заключил|зарегистрировал|супруги|мать|отец)\w*\b)",
                "",
                marked,
            )
            marked = re.sub(
                r"^(?:неверно|опровергнута запись|ошибочно указано)(?: утверждение)?, что ",
                "",
                marked,
            )
        return cls(start, end, raw, marked, names, dates, certainty)

    def births(self):
        emitted = set()
        if self.text.startswith(("у них родил", "у супругов родил", "у этой пары родил")):
            for match in re.finditer(rf"\b{CHILD} {NAME}\s*[—–-]\s*{DATE}", self.text):
                yield int(match[1]), self.dates[int(match[2])][2], None, None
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


# Keep event arguments as local name/date indices until the occurrence resolver
# has distinguished namesakes. A birth modifier is never a wedding date.
APPOSITION = re.compile(rf"(@\d+@),\s*родивш\w+\s+{DATE},?")
PAIR = rf"(?P<a>{NAME})\s+(?:и|с)\s+(?P<b>{NAME})"
INTRO = r"(?:(?:в [^@%.,;]+? (?:указано|записано|отмечено):? |в [^@%.,;]+? записи ))?"
SPOUSES = re.compile(rf"{INTRO}(?:супруги|муж и жена)\s*[:—–-]?\s*{PAIR}")
PARENTS = re.compile(
    rf"(?:(?:в [^@%.,;]+? )?(?:указаны|названы|записаны) |их )?(?:родители|оба родителя|родителями)"
    rf"(?: (?:обоих|этих|их|всех))?(?: детей)?(?: (?:названы|указаны|были|являются))?\s*[:—–-]?\s*{PAIR}"
)
ROLES = re.compile(
    rf"(?P<role>отец|мать)(?: детей| ребенка)?\s*[:—–-]\s*(?P<a>{NAME}),\s*(?:а )?"
    rf"(?!\1)(?:отец|мать)\s*[:—–-]\s*(?P<b>{NAME})"
)
DATE_LABEL = re.compile(
    rf"(?:дата (?:их )?(?:брака|свадьбы)(?: (?:этой пары|супругов))?|"
    rf"(?:их )?(?:брак (?:заключен|зарегистрирован)|свадьба состоялась))\s*[:—–-]?\s*(?P<when>{DATE})"
)

THEY = re.compile(
    rf"(?:(?P<before>{DATE}) )?они (?:(?P<middle>{DATE}) )?{JOINT}(?: (?P<after>{DATE}))?"
)
CHILD_LIST = re.compile(
    rf"^(?:(?:у (?:них|супругов|этой пары) )?(?:(?:было|были) )?"
    rf"(?:(?P<count>{'|'.join(LIST_LIMITS)}|\d{{1,3}}) )?(?:их )?(?:дети|детей|ребенка|сыновья|дочери)\s*[:—–-]\s*"
    rf"|у (?:них|супругов|этой пары) родил(?:ись|ся|ась) (?:дети[: ]+)?|их (?={CHILD} ))(?P<tail>.+)"
)
ITEM = re.compile(
    rf"(?:и )?(?:{CHILD} )?{NAME}(?:[\s,(]+{BORN}\s+(?:в )?{DATE}\)?|"
    rf"\s*[,—–-]\s*{DATE})?(?: в (?:селе|городе|деревне) [а-я-]+)?"
)
SEPARATOR = re.compile(r";\s*|(?:,\s*| (?=и ))(?=(?:и )?(?:сын |дочь |ребенок )?@\d+@)")
ROLE = re.compile(rf"(муж|жена|отец|мать)(?: детей)?\s*[:—–-]\s*{NAME}")
PRONOUN_SURNAME = re.compile(
    rf"^{NAME} (?:родилась(?=.* она (?:приняла|носила) )|родился(?=.* он (?:принял|носил) )) "
    r"%\d+%[;,] (?:после (?:брака|замужества|свадьбы) )?"
    r"(?:она|он) (?:приняла?|носила?) фамилию ([а-я-]+)[.!]?$"
)


@dataclass
class Statement:
    sentence: Sentence
    pair: tuple | None = None
    parent_options: tuple = ()
    role: str | None = None
    wedding: tuple | None = None
    when: str | None = None
    children: tuple = ()
    single: int | None = None
    about: int | None = None
    collective: bool = False
    start: int = 0
    annotations: tuple = ()
    birth_label: bool = False
    named_couple_date: bool = False
    pair_labels: tuple = ()
    spouse_options: tuple = ()
    parents_of_previous: tuple = ()
    birth_subject: int | None = None

    @classmethod
    def parse(cls, s, resolve, births, surname):
        frame = cls(s, start=s.start)
        body = s.text.rstrip(".!")
        if match := ROLE.fullmatch(body):
            frame.role = match[1]
            frame.about = resolve(match[2])
        elif match := SPOUSES.fullmatch(body):
            frame.wedding = (resolve(match["a"]), resolve(match["b"]))
        elif match := PARENTS.fullmatch(body) or ROLES.fullmatch(body):
            refs = (match["a"], match["b"])
            frame.pair = tuple(resolve(ref) for ref in refs)
            frame.parent_options = tuple(s.names[int(ref.strip("@"))].complete for ref in refs)
        elif match := DATE_LABEL.fullmatch(body):
            frame.when = match["when"]
        elif match := THEY.fullmatch(body):
            frame.collective = True
            frame.when = unique([match[k] for k in ("before", "middle", "after") if match[k]])
        elif match := CHILD_LIST.fullmatch(body):
            count = match["count"] or ""
            limit = int(count) if count.isdigit() else LIST_LIMITS.get(count)
            if body.startswith(("их сын ", "их дочь ", "их ребенок ")) or re.search(
                r"\bродил(?:ся|ась) ", body
            ):
                limit = 1
            items = SEPARATOR.split(match["tail"])
            parsed = [ITEM.fullmatch(item.strip()) for item in items]
            if all(parsed) and (limit is None or limit == len(parsed)):
                frame.children = tuple(resolve(item[1]) for item in parsed)
        elif len(s.names) == 1:
            if len(births) == 1:
                frame.single = births[0][0]
            if surname or frame.single:
                frame.about = resolve("0")
        return frame


# Parse complete assertions only. A parenthesized date qualifies the name,
# but does not state that the event was a birth. Keep all original offsets.
ANNOTATION = re.compile(r"(@\d+@) \((%\d+%)\)")
REGISTERED = re.compile(
    rf"(?:(?:из письма родственникам известно, что )?{DATE} зарегистрирован брак между "
    rf"|(?:в семейной тетради )?под датой {DATE} отмечено венчание: ){PAIR}"
)
CERTIFICATE = re.compile(rf"выписка о браке от {DATE}: супругами стали {PAIR}")
ORIGIN = re.compile(
    rf"(?:в выписке о происхождении )?указаны родители: (?P<a>{NAME}) \(мать\) и (?P<b>{NAME}) \(отец\)"
)
FAMILY = re.compile(
    rf"(?:из воспоминаний о семье: )?{PAIR} воспитывали своих родных детей: (?P<tail>.+)"
)
DESCENDANTS = re.compile(r"(?:их дети|запись относится к следующим их детям): (?P<tail>.+)")
ANNOTATED_ROLES = re.compile(rf"{NAME} \((отец|мать)\)(?: и |, ){NAME} \((отец|мать)\)")
NAMED_FAMILY = re.compile(
    rf"(?P<spouses>супруги )?{PAIR} (?:совместно )?воспитывали своих родных детей: (?P<tail>.+)"
)
NAMED_PARENTS = re.compile(
    rf"{NAME} и (?:(?P<spouse>(?:его|ее) супруг[а]?) )?{NAME} являются родителями (?P<tail>.+)"
)
RECORD_CHILDREN = re.compile(
    r"(?:(?:их родные дети|родные дети супругов|их дети)[:—–-] "
    r"|(?P<births>у супругов родились|у них родились|в браке родились)(?:[:—–-] | ))(?P<tail>.+)"
)
RECORD_CHILD = re.compile(
    rf"их (?:общ(?:ий|ая) )?{CHILD}\s*[:—–-]?\s+{NAME}(?: {BORN} {DATE})?(?: в [а-я-]+(?: [а-я-]+){{0,3}})?"
)
RECORDED_MARRIAGE = re.compile(
    rf"(?:первый |второй )?брак {NAME} с {NAME} (?:заключен|зарегистрирован) {DATE}"
    rf"(?: и расторгнут {DATE})?"
)
REGISTERED_MARRIAGE = re.compile(
    rf"(?:первый |второй )?брак {NAME} (?:заключен|зарегистрирован) {DATE} с {NAME}"
)
AFTER_MARRIAGE_SURNAME = re.compile(
    rf"после (?:заключения|регистрации) брака {NAME} (?:приняла|носила) фамилию ([а-я-]+)[.!]?"
)
MARRIAGE_ACT = re.compile(rf"{NAME} (?:заключил[аи]? брак с|вступил[аи]? в брак с) {NAME} {DATE}")
COUPLE_MARRIAGE = re.compile(rf"супруги {JOINT} {DATE}")
NAMED_MARRIAGE_DATE = re.compile(rf"брак {NAME} и {NAME} (?:зарегистрирован|заключен) {DATE}")
PREVIOUS_PARENTS = re.compile(rf"(?:его|ее) родители\s*[:—–-]?\s+{PAIR}")
PRECEDING_BIRTH = re.compile(
    rf"(?:{NAME} {BORN} {DATE}|в [а-я -]+ указан[а]? {NAME}, {BORN} {DATE})"
    r"(?: в (?:селе |городе |деревне )?[а-я-]+)?[.!]?"
)
IDENTITY_DENIAL = re.compile(
    r"\bне (?:должен|следует|можно) (?:отождествлять|отождествляться|смешивать|путать)\b"
)
BIRTH_LIST_LABEL = re.compile(
    r"все перечисленные даты(?: в (?:данном|этом) семейном списке)? являются датами рождения"
)


def family_statement(ground, s, resolve):
    """Verify complete family-record clauses within their paragraph."""
    if s.certainty != "asserted":
        return None
    body = ANNOTATION.sub(r"\1", s.text.rstrip(".!"))
    frame = Statement(s, start=s.start)
    if BIRTH_LIST_LABEL.fullmatch(body):
        frame.birth_label = True
        return frame
    if date := COUPLE_MARRIAGE.fullmatch(body):
        frame.named_couple_date = True
        frame.when = tag(date[1], "%")
        return frame
    if date := NAMED_MARRIAGE_DATE.fullmatch(body):
        frame.named_couple_date = True
        frame.pair_labels = tuple(
            ground.name_parts(s.names[int(index)]) for index in date.groups()[:2]
        )
        frame.when = tag(date[3], "%")
        return frame
    if pair := PREVIOUS_PARENTS.fullmatch(body):
        candidates = tuple(resolve(pair[k]) for k in ("a", "b"))
        if valid_pair(candidates) and all(
            ground.full_name(s.names[int(pair[k].strip("@"))], code)
            for k, code in zip(("a", "b"), candidates, strict=True)
        ):
            frame.parents_of_previous = candidates
        return frame
    roles = ANNOTATED_ROLES.fullmatch(body)
    household = NAMED_FAMILY.fullmatch(body)
    parents = NAMED_PARENTS.fullmatch(body)
    children = RECORD_CHILDREN.fullmatch(body)
    child = RECORD_CHILD.fullmatch(body)
    registered = REGISTERED_MARRIAGE.fullmatch(body)
    if registered and body.startswith("второй брак "):
        first, _, second = registered.groups()
        left, right = s.names[int(first)], s.names[int(second)]
        if (
            not left.complete
            and len(ground.name_parts(left)) >= 2
            and (code := resolve(second)) is not None
            and ground.full_name(right, code)
        ):
            frame.spouse_options = (left.candidates, code)
            frame.when = tag(registered[2], "%")
            return frame
    marriage = registered or RECORDED_MARRIAGE.fullmatch(body) or MARRIAGE_ACT.fullmatch(body)
    if not any((roles, household, parents, children, child, marriage)):
        return None

    ids = []
    for i, occurrence in enumerate(s.names):
        code = resolve(str(i))
        if (
            code is None
            or not ground.full_name(occurrence, code)
            or len(ground.people[code].name.split()) < 2
        ):
            return None
        ids.append(code)
    if len(set(ids)) != len(ids):
        return frame
    qualifiers = []
    for item in ANNOTATION.finditer(s.text):
        code = ids[int(item[1][1:-1])]
        value = s.dates[int(item[2][1:-1])][2]
        if value.precision != "exact" or ground.people[code].born not in (None, value.value):
            return frame
        qualifiers.append((code, value))

    if roles:
        if roles[2] != roles[4]:
            frame.pair = tuple(ids)
            frame.annotations = tuple(qualifiers)
    elif marriage:
        frame.wedding = tuple(ids)
        frame.when = tag(marriage[2 if registered else 3], "%")
    elif child:
        frame.children = tuple(ids)
    else:
        match = household or parents or children
        parsed = [ITEM.fullmatch(item) for item in SEPARATOR.split(match["tail"])]
        if not all(parsed):
            return frame
        children_ids = tuple(ids[int(item[1])] for item in parsed)
        if household or parents:
            if (household and household["spouses"]) or (parents and parents["spouse"]):
                frame.wedding = tuple(ids[:2])
            for code in children_ids:
                ground.parents(code, ids[:2], s)
        else:
            frame.children = children_ids
            frame.annotations = tuple(qualifiers)
            if children["births"]:
                for item in parsed:
                    date = item[2] or item[3]
                    if date is not None:
                        value = s.dates[int(date)][2]
                        if value.precision == "exact":
                            ground.add(
                                ids[int(item[1])], "birth_date", value.value, s, raw=value.original
                            )
    return frame


def record_statement(ground, s, resolve):
    if s.certainty != "asserted" or not ANNOTATION.search(s.text):
        return None
    body = ANNOTATION.sub(r"\1", s.text.rstrip(".!"))
    marriage = REGISTERED.fullmatch(body)
    certificate = CERTIFICATE.fullmatch(body)
    family = FAMILY.fullmatch(body)
    children = DESCENDANTS.fullmatch(body)
    match = (
        marriage
        or certificate
        or family
        or children
        or ORIGIN.fullmatch(body)
        or ROLES.fullmatch(body)
    )
    if not match:
        return None
    frame = Statement(s, start=s.start)
    ids = []
    for i, occurrence in enumerate(s.names):
        code = resolve(str(i))
        if code not in occurrence.complete or len(ground.people[code].name.split()) < 2:
            return frame
        ids.append(code)
    if len(set(ids)) != len(ids):
        return frame
    for item in ANNOTATION.finditer(s.text):
        code = ids[int(item[1][1:-1])]
        value = s.dates[int(item[2][1:-1])][2]
        if value.precision != "exact" or ground.people[code].born not in (None, value.value):
            return frame
    if marriage or certificate:
        frame.wedding = tuple(ids)
        if marriage:
            frame.when = tag(marriage[1] or marriage[2], "%")
    elif family or children:
        items = SEPARATOR.split(match["tail"])
        if not all(re.fullmatch(r"(?:и )?@\d+@", item.strip()) for item in items):
            return frame
        if family:
            for child in ids[2:]:
                ground.parents(child, ids[:2], s)
        else:
            frame.children = tuple(ids)
    else:
        frame.pair = tuple(ids)
    return frame


def valid_pair(pair):
    return pair and None not in pair and len(set(pair)) == 2


def combine_roles(frames):
    """Two consecutive complementary labels form a single named pair."""
    result = []
    for frame in frames:
        if result and frame.role and result[-1].role:
            previous = result[-1]
            roles = {previous.role, frame.role}
            spouses = roles == {"муж", "жена"}
            if (
                spouses or roles == {"отец", "мать"}
            ) and previous.sentence.certainty == frame.sentence.certainty == "asserted":
                pair = (previous.about, frame.about)
                result[-1] = Statement(
                    frame.sentence,
                    start=previous.start,
                    wedding=pair if spouses else None,
                    pair=None if spouses else pair,
                )
                continue
        result.append(frame)
    return result


def link_statements(ground, frames):
    """Join explicitly related clauses within one paragraph, in either order."""
    frames = combine_roles(frames)
    for i, frame in enumerate(frames):
        s = frame.sentence
        if s.certainty != "asserted":
            if valid_pair(frame.wedding):
                ground.wedding(frame.wedding, s, frame.start, frame.when)
            continue
        if ground.family_records and i and frame.parents_of_previous:
            previous = frames[i - 1]
            if previous.birth_subject is not None and previous.sentence.certainty == "asserted":
                ground.parents(
                    previous.birth_subject, frame.parents_of_previous, s, start=previous.start
                )
        if ground.family_records and i and frame.spouse_options:
            previous = frames[i - 1]
            if previous.children and previous.sentence.certainty == "asserted" and i >= 2:
                previous = frames[i - 2]
            options, right = frame.spouse_options
            if (
                previous.sentence.certainty == "asserted"
                and valid_pair(previous.wedding)
                and right not in previous.wedding
            ):
                if (left := unique(options.intersection(previous.wedding))) is not None:
                    frame.wedding = (left, right)
                    frame.start = previous.start
        if ground.family_records and i >= 2:
            pair, listing = frames[i - 2 : i]
            if (
                pair.sentence.certainty == listing.sentence.certainty == "asserted"
                and valid_pair(pair.pair)
                and listing.children
                and not set(pair.pair).intersection(listing.children)
            ):
                if frame.named_couple_date and (
                    not frame.pair_labels or agrees_with_pair(ground, frame.pair_labels, pair.pair)
                ):
                    ground.wedding(pair.pair, s, pair.start, frame.when)
                elif frame.birth_label and listing.annotations:
                    for code, value in (*pair.annotations, *listing.annotations):
                        ground.add(
                            code, "birth_date", value.value, s, start=pair.start, raw=value.original
                        )
        if frame.collective and i >= 2:
            previous = frames[i - 2 : i]
            if all(f.single and f.sentence.certainty == "asserted" for f in previous) and not (
                i > 2 and frames[i - 3].single
            ):
                frame.wedding = tuple(f.single for f in previous)
                frame.start = previous[0].sentence.start
        if valid_pair(frame.wedding):
            start = frame.start
            ground.wedding(frame.wedding, s, start, frame.when)
        if frame.when and not frame.collective and not frame.wedding:
            adjacent = list(nearby_couples(frames, i))
            if len(adjacent) == 1:
                other = adjacent[0]
                ground.wedding(
                    other.wedding,
                    replace(s, end=max(s.end, other.sentence.end)),
                    min(s.start, other.start),
                    frame.when,
                )
        if frame.children and None not in frame.children:
            link_children(ground, frames, i)


def agrees_with_pair(ground, labels, pair):
    if len(labels) != 2 or any(len(label) < 2 for label in labels):
        return False
    names = [
        tuple(name_key(w[0]) for w in NAME_TOKEN.finditer(ground.people[code].name))
        for code in pair
    ]
    return (
        sum(
            all(
                same_name_form(label, name[: len(label)], ground.name_forms)
                for label, name in zip(labels, order, strict=True)
            )
            for order in (names, names[::-1])
        )
        == 1
    )


def nearby_couples(frames, i, *, backwards_only=False):
    """Stop at a topic change, doubtful clause, or the first pair on each side."""
    for step in [-1] if backwards_only else [-1, 1]:
        subjects = set()
        for distance in range(1, 5):
            j = i + distance * step
            if not 0 <= j < len(frames):
                break
            other = frames[j]
            if other.sentence.certainty != "asserted" or other.role:
                break
            if other.wedding:
                if valid_pair(other.wedding) and subjects.issubset(other.wedding):
                    yield other
                break
            if (
                backwards_only
                and other.children
                and None not in other.children
                and other.sentence.text.startswith(("их сын ", "их дочь "))
            ):
                continue
            if other.about:
                subjects.add(other.about)
            elif not (backwards_only and other.when and not other.collective):
                break


def link_children(ground, frames, i):
    frame = frames[i]
    s = frame.sentence
    candidates = []
    for j in (i - 1, i + 1):
        if 0 <= j < len(frames) and frames[j].pair:
            candidates.append(frames[j])
    # A possessive list can refer back across facts about the same couple,
    # never across an unrelated subject, speculation or a paragraph break.
    if s.text.startswith(("у них ", "у супругов ", "у этой пары ", "их ")) or (
        ground.family_records and s.text.startswith(("родные дети супругов", "в браке родились"))
    ):
        candidates.extend(nearby_couples(frames, i, backwards_only=True))
    # A following parental declaration may repeat a namesake without
    # the modifier. Require both full names to match the dated couple.
    pairs = [f.wedding for f in candidates if valid_pair(f.wedding)]
    if len(pairs) == 1:
        for candidate in candidates:
            if candidate.pair and not valid_pair(candidate.pair):
                resolved = tuple(
                    unique(opts.intersection(pairs[0])) for opts in candidate.parent_options
                )
                if valid_pair(resolved) and candidate.parent_options:
                    candidate.pair = resolved
                    candidate.start = min(
                        candidate.start, next(f.start for f in candidates if f.wedding)
                    )
    if not candidates or any(
        f.sentence.certainty != "asserted" or not valid_pair(f.pair or f.wedding)
        for f in candidates
    ):
        return
    pairs = {frozenset(f.pair or f.wedding) for f in candidates}
    if len(pairs) != 1:
        return
    parent = candidates[0]
    adults = parent.pair or parent.wedding
    if set(adults).intersection(frame.children):
        return
    for child in frame.children:
        ground.parents(
            child,
            adults,
            max((s, parent.sentence), key=lambda x: x.end),
            start=min(s.start, parent.start),
        )


class Grounding:
    def __init__(
        self,
        request,
        response,
        start,
        end,
        check_cancelled,
        lexicon=None,
        *,
        recover=True,
        records=False,
        family_records=False,
    ):
        self.recover = recover
        self.records = records
        self.family_records = family_records
        self.name_forms = record_name_forms if family_records else forms
        self.text = request.text
        self.context = {}
        for code, name, *_ in response.people:
            span = response.anchors.get(str(code))
            if span:
                a, b = span
                raw = self.text[start + a : start + b]
                if b > end - start or not same_name_form(
                    name_key(raw).split(), name_key(name).split(), self.name_forms
                ):
                    raise ValueError("Invalid source anchor in checkpoint")
                self.context[code] = (start + a, start + b)
        self.people = {row[0]: Candidate(*row) for row in response.people}
        self.repairs = {}
        self.surname_candidates = response.surname_changes
        self.proofs = defaultdict(list)
        self.nonaffirmed = defaultdict(set)
        self.ambiguous_roles = set()
        lexicon = lexicon if lexicon is not None else SourceLexicon.read(self.text)
        self.source_names = lexicon.names
        self.explicit_aliases = defaultdict(set)
        self.complete_spans = defaultdict(set)
        self.merges = []
        self.recovered = set()
        self.anchors = {}
        self.repeated = defaultdict(list)
        self.observations = defaultdict(set)
        self.observed = set()
        self.ambiguous = set()
        self.birth_occurrences = defaultdict(dict)
        self.qualifiers = defaultdict(set)
        self.namesakes = set()
        self.aliases = {}
        self.cores = defaultdict(set)
        self.normalization_seconds = 0.0
        self.normalized_dates = self.exact_dates = 0
        started = perf_counter()
        lookup = name_patterns(self.people.values(), variants=self.name_forms)
        self.identity_seconds = perf_counter() - started
        for low, high in paragraphs(self.text, start, end):
            couple = recent = None
            frames = []
            for a, b in sentences(self.text, low, high):
                check_cancelled()
                sentence = self.sentence(a, b, lookup)
                couples, born, frame = self.read(sentence, couple, recent, lookup)
                frames.append(frame)
                recent = born
                couple = couples
            link_statements(self, frames)
        # A denial in another window can veto a claim with explicit full names.
        # It cannot provide an anchor, a new relation or cross-window coreference.
        for a, b in lexicon.denials:
            if b <= start or end <= a:
                check_cancelled()
                sentence = self.sentence(a, b, lookup)
                sentence.names = [
                    replace(occurrence, candidates=occurrence.complete)
                    for occurrence in sentence.names
                ]
                _, _, frame = self.read(sentence, None, None, lookup, observe=False)
                link_statements(self, [frame])
        for code, options in self.repeated.items():
            if (
                len(self.qualifiers[code]) > 1
                or len(self.birth_occurrences[code]) > 1
                or (code in self.namesakes and len({anchor.start for anchor in options}) > 1)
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
        names = list(occurrences(self.text, start, end, lookup, self.name_forms))
        if self.context:
            from genealogy_extraction.semantic_context import restrict_occurrences

            names = list(restrict_occurrences(names, self.context))
        self.identity_seconds += perf_counter() - began
        began = perf_counter()
        # A month word inside an anchored name (e.g. Марта) must not
        # overwrite the name token and orphan its actual birth date.
        dates = [
            (lo, hi, value)
            for lo, hi, value in temporal_evidence(raw)
            if not any(n.start <= start + lo and start + hi <= n.end for n in names)
        ]
        self.normalized_dates += len(dates)
        self.exact_dates += sum(value.precision == "exact" for _, _, value in dates)
        self.normalization_seconds += perf_counter() - began
        sentence = Sentence.read(raw, start, end, names, dates)
        if self.recover:
            # Only the parsing view loses the modifier. Proofs retain it.
            sentence.text = re.sub(
                r"(?<=@) ?\((?:в девичестве|урожденная) [а-я-]+\)", "", sentence.text
            )
        return sentence

    def add(self, code, predicate, value, s, *, start=None, raw=None, related=None):
        start = s.start if start is None else start
        start = min(start, *(self.aliases.get(item, start) for item in (code, related)))
        proof = Proof(code, predicate, value, start, s.end, raw, related)
        if s.certainty == "asserted":
            self.proofs[proof.key].append(proof)
        else:
            self.nonaffirmed[proof.key].add(s.certainty)

    def remember(self, code, occurrence, *, birth=False):
        if code in occurrence.complete:
            self.repeated[code].append(occurrence)
            if birth:
                self.anchors.setdefault(code, occurrence)

    def add_alias(self, code, name, start, lookup):
        if name_key(name) == name_key(self.people[code].name):
            return
        self.aliases.setdefault(code, start)
        self.explicit_aliases[code].add(tuple(name_key(w[0]) for w in NAME_TOKEN.finditer(name)))
        person = replace(self.people[code], name=name)
        for word, options in name_patterns([person], alias=True, variants=self.name_forms).items():
            lookup[word].extend(options)

    def name_parts(self, occurrence):
        raw = self.text[occurrence.start : occurrence.end]
        return tuple(name_key(w[0]) for w in NAME_TOKEN.finditer(raw))

    def full_name(self, occurrence, code):
        if code in occurrence.complete:
            return True
        parts = self.name_parts(occurrence)
        return self.family_records and any(
            same_name_form(parts, alias, self.name_forms) for alias in self.explicit_aliases[code]
        )

    def competes_with_source(self, occurrence, code):
        raw = self.text[occurrence.start : occurrence.end]
        short = tuple(name_key(w[0]) for w in NAME_TOKEN.finditer(raw))
        candidate = tuple(name_key(w[0]) for w in NAME_TOKEN.finditer(self.people[code].name))

        possible = self.source_names.get(short[0], ())

        def agrees(parts):
            if same_name_form(short, parts[: len(short)], self.name_forms):
                return True
            if len(parts) < 2:
                return False
            initials = tuple(word[:1] + "." for word in parts[:-1])
            return same_name_form(short, initials + parts[-1:], self.name_forms) or same_name_form(
                short, parts[-1:] + initials, self.name_forms
            )

        if len(short) > 1 and not any(word.endswith(".") for word in short):
            if same_name_form(short, candidate, self.name_forms) and not any(
                len(parts) > len(short) and agrees(parts) for parts in possible
            ):
                return False
        return any(
            agrees(parts)
            and not same_name_form(parts, candidate)
            and not any(same_name_form(parts, alias) for alias in self.explicit_aliases[code])
            for parts in possible
        )

    def resolve_options(self, occurrence, pool=None):
        options = occurrence.candidates if pool is None else occurrence.candidates & pool
        allowed = {code for code in options if not self.competes_with_source(occurrence, code)}
        self.ambiguous_roles.update(options - allowed)
        return allowed

    def read(self, s, couple, recent, lookup, *, observe=True):
        asserted = s.certainty == "asserted"
        bindings = {}
        births = []
        if self.records and observe and asserted:
            for item in ANNOTATION.finditer(s.text):
                occurrence = s.names[int(item[1][1:-1])]
                value = s.dates[int(item[2][1:-1])][2]
                if value.precision == "exact":
                    for code in occurrence.complete:
                        self.qualifiers[code].add(value.value)
        for occurrence in s.names if observe else ():
            self.observed.update(occurrence.candidates)
            for code in occurrence.complete:
                self.complete_spans[code].add((occurrence.start, occurrence.end))
            for code in occurrence.candidates:
                self.observations[code].add((occurrence.start, occurrence.end))
            if (code := unique(occurrence.complete)) is not None and NAMESAKE.search(
                self.text[s.start : occurrence.start]
            ):
                self.namesakes.add(code)
        for name, value, place, gender in s.births():
            occurrence = s.names[name]
            if (
                self.family_records
                and not asserted
                and IDENTITY_DENIAL.search(self.text, s.start, occurrence.start)
            ):
                # The date describes the other person in a denial of identity.
                continue
            options = self.resolve_options(occurrence)
            if len(options) > 1:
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
            if (code := unique(options)) is None:
                continue
            bindings[name] = code
            if asserted:
                self.remember(code, occurrence, birth=True)
            if value.precision == "exact":
                if asserted:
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
            if asserted and gender:
                births.append((code, s.start, gender))

        def resolve(ref, pool=None):
            index = int(ref.strip("@"))
            if index in bindings:
                code = bindings[index]
                return code if pool is None or code in pool else None
            occurrence = s.names[index]
            return unique(self.resolve_options(occurrence, pool))

        for index, occurrence in enumerate(s.names):
            if observe and (code := resolve(str(index))) is not None:
                self.remember(code, occurrence)
                if (
                    asserted
                    and code in occurrence.complete
                    and self.recover
                    and " " in self.people[code].name
                    and (maiden := MAIDEN.match(s.raw, occurrence.end - s.start))
                ):
                    prior = self.people[code].name.rsplit(" ", 1)[0]
                    self.add_alias(code, f"{prior} {maiden[1]}", s.start, lookup)
                if (
                    asserted
                    and code in occurrence.complete
                    and (match := SHORT_ALIAS.match(s.raw, occurrence.end - s.start))
                ):
                    self.add_alias(code, match[1] or match[2], s.start, lookup)

        if match := CHILD_OF.search(s.text):
            child, *parents = match.groups()
            adults = [resolve(ref) for ref in parents if ref]
            parent_set = set(adults)
            child_id = resolve(child)
            if child_id is None and None not in parent_set:
                options = {
                    code
                    for code in self.resolve_options(s.names[int(child)])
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
            limit = 1 if match["role"] in {"сын", "дочь"} else LIST_LIMITS.get(match["count"])
            self.children(
                match["children"],
                [resolve(ref) for ref in match.groups()[:2] if ref],
                s,
                resolve,
                limit=limit,
            )
        main_clause = APPOSITION.sub(r"\1", s.text)
        wedding = WEDDING.match(main_clause) or JOINT_WEDDING.match(main_clause)
        if wedding:
            subject = wedding["subject"]
            left = resolve(subject) if subject.startswith("@") else None
            if recent and subject in {"он", "она"} and (subject == "он") == (recent[2] == "male"):
                left = recent[0]
            right = resolve(wedding["other"])
            if left is not None and right is not None and left != right:
                start = s.start if subject.startswith("@") else recent[1]
                date = unique([wedding[k] for k in ("first_date", "date", "after") if wedding[k]])
                couple = ((left, right), start)
            else:
                couple = None
        surname = (
            SURNAME.search(s.text)
            or SURNAME_PREFIX.match(s.text)
            or PRONOUN_SURNAME.fullmatch(s.text)
        )
        if (
            self.family_records
            and asserted
            and couple
            and (change := AFTER_MARRIAGE_SURNAME.fullmatch(s.text))
        ):
            occurrence = s.names[int(change[1])]
            # The marriage clause supplies the pair. A local
            # given name and patronymic must label exactly one spouse.
            raw_name = self.text[occurrence.start : occurrence.end].split()
            options = occurrence.candidates.intersection(couple[0])
            if (
                len(raw_name) >= 2
                and (code := unique(options)) is not None
                and (raw := self.source_surname(s, change[2], int(change[1])))
            ):
                canonical = self.people[code].name
                if len(canonical.split()) == 3:
                    prior = canonical.rsplit(" ", 1)[0]
                    self.add(code, "married_surname", raw, s, start=couple[1], raw=raw)
                    self.add_alias(code, f"{prior} {raw}", couple[1], lookup)
                    surname = change
        if match := surname:
            code = resolve(match[1], set(couple[0]) if couple else None)
            if code is not None and (raw := self.source_surname(s, match[2], int(match[1]))):
                self.add(code, "married_surname", raw, s, raw=raw)
                prior = self.people[code].name.rsplit(" ", 1)[0]
                if asserted:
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
                if asserted:
                    self.add_alias(code, f"{prior} {proof}", s.start, lookup)
        frame = (
            (family_statement(self, s, resolve) if self.family_records else None)
            or (record_statement(self, s, resolve) if self.records else None)
            or Statement.parse(s, resolve, births, surname)
        )
        if (
            self.family_records
            and asserted
            and len(s.names) == 1
            and 0 in bindings
            and PRECEDING_BIRTH.fullmatch(s.text)
        ):
            if self.full_name(s.names[0], bindings[0]):
                frame.birth_subject = bindings[0]
        if wedding and couple:
            frame.wedding, frame.start = couple
            frame.when = date
        elif not surname:
            couple = None
        return (couple, unique(set(births)), frame) if asserted else (None, None, frame)

    def wedding(self, pair, s, start, date):
        first, second = sorted(pair)
        self.add(first, "spouse", None, s, start=start, related=second)
        if date:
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

    def children(self, tail, adults, s, resolve, *, start=None, limit=None):
        if not self.recover:
            # Version 1 checkpoints refer to disputed claims by their old indices.
            for clause in re.split(r";|,\s+(?=(?:и\s+)?@\d+@)", tail)[:limit]:
                match = re.fullmatch(
                    rf"\s*(?:и\s+)?{NAME}(?:[\s,(]+{BORN}\s+(?:в\s+)?{DATE}\)?)?\s*[.!]?\s*", clause
                )
                if match is None:
                    break
                self.parents(resolve(match[1]), adults, s, start=start)
            return
        clauses = SEPARATOR.split(tail.rstrip(".!"))
        if limit and limit > 1 and len(clauses) < limit:
            return
        for clause in clauses[:limit]:
            match = ITEM.fullmatch(clause.strip())
            if match is None:
                break  # An independent clause ends the explicitly introduced list.
            self.parents(resolve(match[1]), adults, s, start=start)

    def parents(self, code, adults, sentence, *, start=None):
        if code is None or None in adults or not adults or code in adults:
            return
        for adult in adults:
            self.add(code, "parent", None, sentence, start=start, related=adult)
            if sentence.certainty == "asserted":
                self.cores[code].add(adult)
