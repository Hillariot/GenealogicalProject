"""Source-first narrative extraction. Offsets always refer to the unmodified page."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from time import perf_counter

from pydantic import Field, JsonValue

from genealogy_extraction.core import Model
from genealogy_extraction.evidence_values import temporal_evidence
from genealogy_extraction.semantic_grounding import (
    UNCERTAINTY,
    Proof,
    record_name_forms,
    sentences,
)

CONTRACT = "semantic-v4.0/2"
LAYOUT_REVISION = 3
WORD = r"[А-ЯЁІѢ][а-яёіѣъ-]+"
NAME = re.compile(
    rf"(?<!\w)(?:[А-ЯЁ]\.\s*(?:[А-ЯЁ]\.\s*)?{WORD}|{WORD}(?:[ \t]+{WORD}){{1,3}})(?!\w)"
)
PATRONYMIC = re.compile(
    r"(?:вич|вна|ична|ич|вны|вну|вне|вной|вича|вичу|вичем|ичем|ича|ичу|ичны|ичне|ичну|ичной|оглы|кызы)ъ?$",
    re.I,
)
ROLE = re.compile(
    r"^(?:их|его|ее|другой|другая|сын|дочь|отец|мать|архивист|родители|дети|семья|супруги|тот|та|брак|жена|муж|свидетель|затем|это|потом|здесь|позже|в|у|года|ранее|же|оба|бывшая|второй|первый|повторно)$"
)
CUE = re.compile(
    r"\b(?:родил|родив|рожден|рождени|умер|скончал|погиб|смерт|брак|пожен|обвенча|свадьб|разв|расторг|отец|мать|отцом|матерью|родител|сын|доч|дет|усынов|удочер|фамили|тождеств|тезк|родств|супруг|женил|замуж|отчим|мачех)\w*"
)
NEG = re.compile(
    r"\b(?:не|никогда|отрица\w*|ошибоч\w*|нет|неизвест\w*|возможно|предполож\w*|якобы|вероятно)\b"
)
WEDDING = re.compile(
    r"\b(?:обвенчал\w*|поженил\w*|заключ\w* брак|вступил\w* в брак|состояли в браке|состоят в браке|женился на|вышла замуж за|супруги|муж|жена|свадьба|брак\b.*(?:заключен|зарегистрирован|между|состоялся))"
)
BORN = re.compile(r"\b(?:родил(?:ся|ась|ись)|родивш\w+|рожден\w*|дат[аы] рождения)\b")
DIED = re.compile(r"\b(?:умер(?:ла)?|скончал[а-я]+|погиб(?:ла)?|дата смерти)\b")
CHILDREN = re.compile(
    r"^(?:их (?:родные |общие |общая |общий )?(?:дети|сын|дочь|сыновья|дочери)|(?:у (?:них|этой пары|супругов)|в (?:этом )?браке) родились|оба родителя)"
)
ARCHIVE = re.compile(
    r"\b(?:архив\w*|опись|список|справка|удостоверен\w*|выдан\w*|завер\w*|зарегистрирован\w* рождени\w*)\b"
)
ISO = re.compile(r"\d{4}(?:-\d{2}(?:-\d{2})?)?")
BREAK = re.compile(r"\r?\n[ \t]*\r?\n+|\r?\n(?=[ \t]*(?:запись|семья)\s*(?:№|#|[0-9]))", re.I)
SPECIALTIES = {
    "parent": "родитель, ребёнок",
    "marriage": "супруг, супруг, дата или null",
    "constraint": "тип (different/unknown/no_parent/no_marriage), участник, участник",
    "event": "тип (birth_date/death_date/birth_place/death_place/married_surname), участник, значение",
}


def folded(text):
    return text.casefold().replace("ё", "е").replace("ѣ", "е").replace("і", "и")


def wire_name(name):
    """Printable V4 checkpoint representation of an exact source occurrence.

    Whitespace in wrapped initials is presentation only. Never join table
    columns, remove non-whitespace controls, or truncate a malformed OCR
    token to fit the strict SemanticResponse WireText contract.
    """
    if any(not c.isprintable() and c not in "\r\n" for c in name):
        return None
    if re.search(r"\n *\n", name.replace("\r\n", "\n").replace("\r", "\n")):
        return None  # never join names across a blank line
    value = name if name.isprintable() else " ".join(name.split())
    if not value or value != value.strip() or not value.isprintable() or len(value) > 200:
        return None
    return value


@dataclass(frozen=True)
class Mention:
    ref: str
    name: str
    start: int
    end: int


@dataclass
class Record:
    start: int
    end: int
    line_count: int = 1
    mentions: list = field(default_factory=list)
    dates: list = field(default_factory=list)
    claims: list = field(default_factory=list)
    alternatives: list = field(default_factory=list)
    issues: set = field(default_factory=set)
    constraints: list = field(default_factory=list)
    bindings: dict = field(default_factory=dict)
    revision: int = LAYOUT_REVISION
    proposals: list = field(default_factory=list)
    lists: list = field(default_factory=list)
    life: tuple = ()
    inconsistent_lifetimes: tuple[str, ...] = ()
    review_bindings: tuple = ()
    supplemental: frozenset = frozenset()
    invalid_names: list[tuple[int, int]] = field(default_factory=list)


class SemanticV4Reply(Model):
    rows: list[JsonValue] = Field(max_length=500)


def prompt(source, record, kind):
    marked = source[record.start : record.end].rstrip()
    for m in reversed(record.mentions):
        pos = m.start - record.start
        marked = marked[:pos] + f"[{m.ref}]" + marked[pos:]
    # Number each piece after insertion. Only source spans enter published citations.
    marked = "\n".join(f"[L{i}]" + line for i, line in enumerate(marked.splitlines(), 1))
    refs = [m.ref for m in record.mentions]
    first, second = (refs + ["P01", "P02"])[:2]
    example = {
        "parent": [second, first, "L1"],
        "event": ["birth_date", first, "1901-05-04", "L1"],
        "marriage": [first, second, None, "L1"],
        "constraint": ["different", first, second, "L1"],
    }[kind]
    schema = json.dumps({"rows": [example]}, separators=(",", ":"))
    hints = ""
    if record.revision >= 3:
        # Keep the existing wire format. Give actual permitted role names and
        # source addresses, without supplying any proposed answer or raw reply.
        hints = {
            "parent": "Родитель всегда первый. В списке детей учитывай обоих названных родителей.",
            "event": "Сопоставляй краткое имя с полным в этой записи. Не путай дату выписки с событием.",
            "marriage": "Учитывай венчание. Не подставляй даты рождения и выдачи справок.",
            "constraint": "Отсутствие даты не отрицает родство. Для no_parent родитель первый.",
        }[kind] + " "
    return (
        f"{CONTRACT} {kind}. Извлеки только прямо указанные сведения. Учитывай отрицания и смену семьи. "
        f"Порядок полей: {SPECIALTIES[kind]}, строка. Пример формата {schema}. "
        f"{hints}Используй только метки из списка: "
        + ", ".join(refs)
        + ". Не меняй цифры и не включай скобки в ID. "
        'Даты YYYY-MM-DD либо с исходной точностью. Если доказательств нет, верни {"rows":[]}.'
        + (
            "\nУкажи каждого явно названного родителя каждого ребёнка отдельно."
            if kind == "parent"
            else ""
        )
        + "\n"
        + marked
    )


def validate_rows(rows, record, kind, counts, errors=None):
    if errors is None:
        errors = []
    allowed = {m.ref for m in record.mentions}
    width = 2 if kind == "parent" else 3
    seen = set()
    for index, row in enumerate(rows):
        counts["considered"] += 1
        if not isinstance(row, list) or len(row) not in (width, width + 1):
            errors.append(f"rows.{index}: shape")
            counts["shape"] += 1
            continue
        if len(row) > width and (
            not isinstance(row[-1], str)
            or not re.fullmatch(r"L[1-9]\d{0,4}", row[-1])
            or int(row[-1][1:]) > record.line_count
        ):
            counts["hint_mismatch"] += 1
        values = row[:width]
        if record.revision >= 3:
            # Echoing a literal [Pnn] tag is unambiguous. Never guess a
            # different index, renumber IDs, or turn a bare number into a ref.
            slots = {"parent": (0, 1), "marriage": (0, 1), "event": (1,), "constraint": (1, 2)}
            for slot in slots[kind]:
                ref = values[slot]
                if isinstance(ref, str) and re.fullmatch(r"\[P\d+\]", ref) and ref[1:-1] in allowed:
                    values[slot] = ref[1:-1]
                    counts["unwrapped_ref"] += 1
        refs = (
            values[:2]
            if kind in {"parent", "marriage"}
            else values[1:]
            if kind == "constraint"
            else values[1:2]
        )
        if any(not isinstance(r, str) or r not in allowed for r in refs) or len(set(refs)) != len(
            refs
        ):
            slot = next(
                (i for i, r in enumerate(refs) if not isinstance(r, str) or r not in allowed), 1
            )
            errors.append(f"rows.{index}.{slot + int(kind in ('constraint', 'event'))}: reference")
            counts["reference"] += 1
            continue
        if kind in {"marriage", "event"}:
            if values[-1] == "null":
                counts["string_null"] += 1
                values[-1] = None
            if (kind == "event" and (not isinstance(values[-1], str) or not values[-1])) or (
                values[-1] is not None and not isinstance(values[-1], str)
            ):
                errors.append(f"rows.{index}.2: empty_event")
                counts["empty_event"] += 1
                continue
        if kind in {"constraint", "event"} and (
            not isinstance(values[0], str)
            or values[0]
            not in (
                {"different", "unknown", "no_parent", "no_marriage"}
                if kind == "constraint"
                else {"birth_date", "death_date", "birth_place", "death_place", "married_surname"}
            )
        ):
            errors.append(f"rows.{index}: shape")
            counts["shape"] += 1
            continue
        if kind == "marriage":
            values[:2] = sorted(refs)
        key = tuple(values)
        if key in seen:
            counts["duplicate"] += 1
            continue
        seen.add(key)
        yield key


def candidates(source, start, end, revision=LAYOUT_REVISION):
    for match in NAME.finditer(source, start, end):
        a, b = match.span()
        words = match[0].split()
        while words and (
            folded(words[0]) in ROLE_WORDS
            or revision >= 4
            and folded(words[0]) in {"гость", "родитель", "понятой", "крестный", "врач"}
            or revision >= 3
            and (
                folded(words[0]) in ROLE_PREFIXES
                or NEG.fullmatch(folded(words[0]))
                or UNCERTAINTY.fullmatch(words[0])
            )
            or revision >= 2
            and folded(words[0])
            in {
                "данный",
                "данная",
                "вдова",
                "вдовец",
                "сосед",
                "семейная",
                "запись",
                "метрическая",
                "архивная",
                "сводная",
                "список",
                "хроника",
                "город",
                "область",
                "улица",
            }
        ):
            words.pop(0)
        if not words or (len(words) < 2 and "." not in match[0]):
            continue
        a = match.start() + match[0].find(words[0])
        value = source[a:b]
        if (
            revision >= 5
            and len(words) == 2
            and re.search(r"\b(?:в|во)\s+$", source[max(start, a - 6) : a], re.I)
        ):
            from genealogy_extraction.semantic_life import place_value

            if place_value(source[max(start, a - 6) : b], value) != value:
                continue
        if (
            revision >= 3
            and len(words) == 2
            and re.search(
                r"\b(?:сел[ае]|деревн[еи]|город[ае]|пос[её]лк[ае]|станиц[ые])\s+$",
                source[max(start, a - 22) : a],
                re.I,
            )
        ):
            continue
        if re.search(
            r"\b(?:город|село|деревня|область|район|г\.|с\.)\s+$",
            source[max(start, a - 20) : a],
            re.I,
        ):
            continue
        # A two-word locality in the locative can look like a given name
        # and a surname. Require both the case endings and archival context.
        if (
            revision >= 2
            and re.fullmatch(r"[а-я-]+(?:ом|ем) [а-я-]+е", folded(value))
            and re.search(
                r"\b(?:книге|ведомости|описи|городе|селе|деревне) (?:в )?$",
                folded(source[max(start, a - 22) : a]),
            )
        ):
            continue
        if (
            revision >= 3
            and len(words) == 2
            and re.search(r"из\s+$", source[max(start, a - 5) : a], re.I)
            and re.fullmatch(r"[а-я-]+(?:ой|ей|ого|его) [а-я-]+(?:и|а|я)", folded(value))
        ):
            continue
        if any(
            folded(word) in {"область", "район", "россия", "книга", "архив", "губерния", "округ"}
            for word in words
        ):
            continue
        if value.isupper() or len(words) > 4:
            continue
        yield value, a, b


ROLE_WORDS = set(ROLE.pattern[4:-2].split("|"))
ROLE_PREFIXES = {
    "соседка",
    "этот",
    "эта",
    "карточка",
    "свидетельница",
    "отцом",
    "матерью",
    "родителем",
    "родителями",
    "сыном",
    "дочерью",
    "ребенком",
    "супругом",
    "супругой",
}


def segments(text, start, end):
    """Split numbered records, explicit lists and clauses while retaining original offsets."""
    boundary = re.compile(r"\r?\n(?=[ \t]*(?:[-•–—]|\d+[.)]|[А-ЯЁ]))|;\s+(?=[А-ЯЁ])|(?<=:)\s*\r?\n")
    for a, b in sentences(text, start, end):
        cursor = a
        for match in boundary.finditer(text, a, b):
            if text[cursor : match.start()].strip():
                yield cursor, match.start()
            cursor = match.end()
        if text[cursor:b].strip():
            yield cursor, b


def analyze(source, revision=LAYOUT_REVISION):
    records = []
    counter = 0
    for part in BREAK.finditer(source):
        records.append(Record(records[-1].end if records else 0, part.end()))
    if not records or records[-1].end < len(source):
        records.append(Record(records[-1].end if records else 0, len(source)))
    for rec in records:
        rec.revision = revision
        rec.line_count = max(1, len(source[rec.start : rec.end].splitlines()))
        for name, a, b in candidates(source, rec.start, rec.end, revision):
            counter += 1
            if revision >= 7 and "\t" in name:
                continue  # preserve the deliberate TSV column boundary
            if wire_name(name) is None:
                rec.invalid_names.append((a, b))
                continue
            rec.mentions.append(Mention(f"P{counter:02}", name, a, b))
        rec.dates = [
            (rec.start + a, rec.start + b, d.value)
            for a, b, d in temporal_evidence(source[rec.start : rec.end])
        ]
        parse_record(source, rec)
        if revision >= 2:
            from genealogy_extraction.semantic_family import family_evidence
            from genealogy_extraction.semantic_proposals import gaps

            family_evidence(source, rec)
            gaps(rec, source)
        verify_alternatives(source, rec)
        if revision >= 3:
            from genealogy_extraction.semantic_frames import enrich

            enrich(source, rec)
        if revision >= 4:
            from genealogy_extraction.semantic_v41 import enrich_surnames

            enrich_surnames(source, rec)
        if revision >= 5:
            from genealogy_extraction.semantic_life import enrich_life

            enrich_life(source, rec)
        if revision >= 7:
            from genealogy_extraction.semantic_bindings42 import bindings
            from genealogy_extraction.semantic_evidence42 import enrich as enrich_roles

            enrich_roles(source, rec)
            # Separate, append-only review input. Never shift the F catalog
            # or include these in the automatic source recovery path.
            rec.review_bindings = tuple(bindings(source, rec))
    if revision >= 7:
        from genealogy_extraction.semantic_discovery42 import index

        for rec in records:
            counter = index(source, rec, counter)
    return records


def parse_record(source, rec):
    if rec.revision >= 6:
        from genealogy_extraction import semantic_pairs

    couple = None
    previous = None
    listing = False
    list_start = rec.start
    for start, end in segments(source, rec.start, rec.end):
        raw = source[start:end]
        body = folded(raw).strip().rstrip(".!")
        people = [m for m in rec.mentions if start <= m.start < m.end <= end]
        dates = [(a, b, d) for a, b, d in rec.dates if start <= a < b <= end]

        def assert_fact(kind, one, other=None, value=None, low=start, high=end):
            if one and one != other:
                rec.claims.append((kind, one.ref, other.ref if other else None, value, low, high))

        if re.search(r"втор(?:ой|ая|ично)|повторно|новый брак|другая семья|другие родители", body):
            listing = False
            couple = None
            rec.lists.clear()
        if rec.revision >= 2 and UNCERTAINTY.search(
            re.sub(r"\b(?:усыновил[аи]?|удочерил[аи]?|усыновителем)\b", "", body)
        ):
            if CUE.search(body):
                rec.issues.add("constraint")
            couple = previous = None
            listing = False
            rec.lists.clear()
            continue
        if NEG.search(body):
            if len(people) == 2:
                left, right = people
                if re.search(
                    r"другой человек|разные люди|не один и тот же|не отождествлять|не тот же", body
                ):
                    kind = "different"
                elif rec.revision >= 6 and semantic_pairs.MISSING.search(body):
                    kind = "unknown"
                elif rec.revision >= 6 and re.search(
                    r"\b(?:не вступал[аи]? в брак|не (?:был[аи]? )?заключен брак|"
                    r"брак не (?:был )?заключен|не поженились|не заключили брак)\b",
                    body,
                ):
                    kind = "no_marriage"
                elif re.search("отцом|матерью|отец|мать|родител|сын|доч", body):
                    kind = "no_parent"
                elif re.search("супруг|браке|женат|замуж", body):
                    kind = "no_marriage"
                else:
                    kind = "unknown"
                if (
                    rec.revision >= 2
                    and kind == "no_parent"
                    and re.search(r"\b(?:сын(?:ом)?|дочь|дочерью)\b", body)
                ):
                    left, right = right, left
                rec.constraints.append((kind, left.ref, right.ref, start, end))
            if CUE.search(body):
                rec.issues.add("constraint")
            couple = previous = None
            listing = False
            continue
        if re.search("разные люди|разные лица|запрещено объединять", body) and len(people) == 2:
            rec.constraints.append(("different", *(p.ref for p in people), start, end))
            couple = None
            continue
        if re.search("приемн|усынов|удочер|отчим|мачех|опекун", body):
            if len(people) == 2 and re.fullmatch(
                r"\s*[,—–-]?\s*(?:официально )?(?:усыновил[аи]?|удочерил[аи]?|является усыновителем)\s+",
                folded(source[people[0].end : people[1].start]),
            ):
                assert_fact("adoptive_parent", *people)
            else:
                rec.issues.add("parent")
            couple = previous = None
            listing = False
            continue
        if ARCHIVE.search(body):
            if CUE.search(body):
                rec.issues.add("event")
            couple = None
            listing = False
            continue
        divorce = (
            semantic_pairs.divorce_event(body)
            if rec.revision >= 6
            else re.search("развод|развел|расторг", body)
        )
        if divorce and not (
            rec.revision >= 3 and re.match(r"после (?:развода|расторжения)\b", body)
        ):
            rec.issues.add("marriage")
            # In a compound statement only the family grammar can tell which
            # event owns a single date.
            if rec.revision >= 6 and semantic_pairs.UNION.search(body):
                couple = None
                listing = False
                continue
            if len(people) == 2:
                pair = people
            elif (
                not people
                and couple
                and (
                    re.match("они |их брак", body)
                    or rec.revision >= 6
                    and re.match(r"брак (?:был )?расторгнут\b", body)
                )
            ):
                pair = couple[0]
            else:
                pair = None
            if pair and len(dates) <= 1:
                assert_fact("divorce", *pair, low=couple[1] if couple and not people else start)
                if dates and ISO.fullmatch(dates[0][2] or ""):
                    assert_fact(
                        "divorce_date",
                        *pair,
                        value=dates[0][2],
                        low=couple[1] if couple and not people else start,
                    )
                rec.issues.discard("marriage")
            couple = None
            listing = False
            continue
        if (
            len(people) == 2
            and re.fullmatch(r"(?:его|ее) родители\s*[:—–-]?\s*[^.,;]+", body)
            and previous
        ):
            for parent in people:
                assert_fact("parent", parent, previous, low=previous.start)
            couple = people, start
            previous = None
            continue
        if len(people) == 2:
            first, second = people
            join = folded(source[first.end : second.start]).strip(" —–-,:")
            if join in {"сын", "дочь", "ребенок"}:
                assert_fact("parent", second, first)
            if join in {"отец", "мать", "родитель", "был отцом", "была матерью"} and not (
                rec.revision >= 2
                and re.search(r"\b(?:отец|мать)\b", folded(source[start : first.start]))
            ):
                assert_fact("parent", first, second)
            if re.fullmatch(
                r"(?:биологический отец|биологическая мать|биологический родитель)", join
            ):
                assert_fact("biological_parent", first, second)
            if re.search(r"\b(?:родители|отец и мать)\b", body) and not re.search(
                "дети|ребенок", body
            ):
                couple = people, start
                listing = False
                continue
            if (
                WEDDING.search(body)
                and not re.search("родител|сын|дочь", body)
                and (
                    rec.revision < 6
                    or semantic_pairs.WEDDING.search(body)
                    and not semantic_pairs.NOT_FINAL.search(body)
                    and not semantic_pairs.ATTENDEES.search(body)
                )
            ):
                couple = people, start
                listing = False
                assert_fact("spouse", first, second)
                if (
                    len(dates) == 1
                    and ISO.fullmatch(dates[0][2] or "")
                    and not (BORN.search(body) or DIED.search(body))
                ):
                    assert_fact("marriage_date", first, second, dates[0][2])
                previous = None
                continue
        if len(people) == 2 and re.match(r"(?:оба )?родител[ия]", body):
            couple = people, start
            previous = None
            listing = False
            continue
        if listing and rec.lists and re.search("дат[ыа] рождения", body):
            for child, values, lo, _ in rec.lists:
                if len(values) == 1 and ISO.fullmatch(values[0] or ""):
                    assert_fact("birth_date", child, value=values[0], low=lo)
            rec.lists.clear()
            listing = False
            couple = None
            continue
        # Bind a named pair to an inline list only if the child role
        # follows that pair with a verifiable grammatical boundary.
        if len(people) >= 3:
            pair = people[:2]
            left, right = pair
            bridge = folded(source[left.end : right.start]).strip(" ,;—-")
            rel = folded(source[right.end : people[2].start]).strip(" ,;—–:-")
            if (
                bridge == "и"
                and re.fullmatch(r"(?:его |ее |биологические )?родители", rel)
                and len(people) == 3
            ):
                rec.issues.add("parent")
                couple = None
                continue
            if (
                len(people) == 3
                and re.fullmatch(
                    r"(?:сын|дочь|ребенок|родители|(?:родител[ия]|отец и мать) ребенка|мальчика|девочки)",
                    bridge,
                )
                and rel == "и"
            ):
                for adult in people[1:]:
                    assert_fact("parent", adult, people[0])
                couple = people[1:], start
                listing = False
                continue
            if (
                bridge == "и"
                and re.fullmatch(
                    r"(?:их (?:родные |общие )?дети|родители|имели детей|родители детей|родные родители|"
                    r"родители ребенка|родители девочки|родители мальчика|стали родителями|"
                    r"(?:в (?:их )?браке )?родились(?: сын| дочь)?|"
                    r"(?:(?:вступили в брак|поженились|обвенчались)[,; ]+)?(?:у них родились|их дети|в браке родились)(?: сын| дочь)?)",
                    rel,
                )
                and not re.search(
                    "внук|племянник|усынов|воспит|подопечн|отчим|сестра|двоюрод", body
                )
            ):
                if WEDDING.search(rel):
                    assert_fact("spouse", left, right)
                for pos, child in enumerate(people[2:], 2):
                    if pos > 2:
                        bridge_text = folded(source[people[pos - 1].end : child.start])
                        if (
                            re.search(
                                r"\b(?:жена|муж|мать|отец|свадьба|брак|женат|жила|а также их внук)\b",
                                bridge_text,
                            )
                            or rec.revision >= 2
                            and re.search(r"\b(?:свидетел|сосед|архивист|гост)", bridge_text)
                        ):
                            rec.issues.add("parent")
                            break
                    for adult in pair:
                        assert_fact("parent", adult, child)
                    following = people[pos + 1].start if pos + 1 < len(people) else end
                    own = [v for lo, hi, v in dates if child.end <= lo < hi <= following]
                    if (
                        len(own) == 1
                        and ISO.fullmatch(own[0] or "")
                        and (
                            BORN.search(folded(source[child.end : following]))
                            or "родились" in rel
                            and re.match(r"\s*[—–-]", source[child.end : following])
                        )
                    ):
                        assert_fact("birth_date", child, value=own[0])
                listing = False
                couple = pair, start
                continue
        child_intro = CHILDREN.match(body)
        if rec.revision >= 5 and couple and len(people) == 1 and not child_intro:
            child_intro = re.fullmatch(
                r"\s*(?:у (?:них|супругов|этой пары)|в (?:этом браке|семье)) "
                r"(?:родился сын|родилась дочь|родился ребенок)\s*[—:-]?\s*",
                folded(source[start : people[0].start]),
            )
        if couple and (child_intro or listing):
            if child_intro:
                rec.lists.clear()
                listing = not people and body.endswith((":", "—", "-"))
                list_start = start
            elif not re.match(r"^(?:[-•–—]|\d+[.)]|[А-ЯЁ])", raw.strip()):
                listing = False
                couple = None
                continue
            if not people and listing:
                continue
            if (
                listing
                and not child_intro
                and (
                    len(people) != 1
                    or not re.fullmatch(r"[\s0-9.()•–—-]*", source[start : people[0].start])
                    or CUE.search(body)
                    and not re.search("родил|рожден", body)
                )
            ):
                listing = False
                couple = None
                rec.issues.add("parent")
                continue
            if not people or any(
                WEDDING.search(folded(source[child.end : end]))
                or DIED.search(folded(source[child.end : end]))
                for child in people
            ):
                listing = False
                couple = None
                rec.issues.add("parent")
                continue
            parents, low = couple
            if (
                re.search(r"\b(?:жена|муж|мать|отец|супруги|племянник|внук|брат|сестра)\b", body)
                or rec.revision >= 2
                and re.search(r"\b(?:свидетел|сосед|архивист|гост)", body)
            ):
                rec.issues.add("parent")
                couple = None
                listing = False
                continue
            for i, child in enumerate(people):
                stop = people[i + 1].start if i + 1 < len(people) else end
                for parent in parents:
                    assert_fact("parent", parent, child, low=low)
                own = [d for a, b, d in dates if child.end <= a < b <= stop]
                after = folded(source[child.end : stop])
                if (
                    len(own) == 1
                    and ISO.fullmatch(own[0] or "")
                    and (BORN.search(after) or ("родил" in body and re.match(r"\s*[—–-]", after)))
                ):
                    assert_fact("birth_date", child, value=own[0], low=list_start)
                elif own:
                    rec.lists.append((child, own, start, end))
            continue
        if rec.lists and re.search("дат[ыа] рождения", body):
            for child, values, lo, _ in rec.lists:
                if len(values) == 1 and ISO.fullmatch(values[0] or ""):
                    assert_fact("birth_date", child, value=values[0], low=lo)
            rec.lists.clear()
            listing = False
            continue
        rec.lists.clear()
        listing = False
        couple = None
        previous = people[0] if len(people) == 1 and BORN.search(body) else None
        if len(people) == 1 and bool(BORN.search(body)) != bool(DIED.search(body)):
            person = people[0]
            event = "birth" if BORN.search(body) else "death"
            if (
                len(dates) == 1
                and ISO.fullmatch(dates[0][2] or "")
                and not (
                    re.search(
                        r"\b(?:около|примерно|приблизительно|после|до|между|ориентировочно)\b", body
                    )
                    or WEDDING.search(body)
                    or re.search(r"\b(?:брак|развод|опис[ьи]|документ|архив|крещени|выписк)", body)
                )
            ):
                assert_fact(event + "_date", person, value=dates[0][2])
            if where := re.search(
                r"\bв (?:городе |селе |деревне )?([А-ЯЁ][а-яё-]+)[.!]?$", raw.strip()
            ):
                assert_fact(event + "_place", person, value=where[1])
        if not people and CUE.search(body) and re.search(r"\b[А-ЯЁ][а-яё]+", raw):
            rec.issues.add("event")
        if CUE.search(body) and not any(a <= start and b >= end for *_, a, b in rec.claims):
            rec.issues.add(
                "parent"
                if re.search("дет|сын|доч|родител|мать|отец|отцом|матерью", body)
                else "marriage"
                if WEDDING.search(body) or "брак" in body
                else "event"
            )
    for a, b, _ in rec.dates:
        if not any(low <= a < b <= high and value for _, _, _, value, low, high in rec.claims):
            rec.issues.add("event")


def identity_key(name):
    words = folded(name).split()
    if len(words) == 3 and PATRONYMIC.search(words[-1]):
        words = words[1:] + words[:1]
    return tuple(words)


def identity_plan(source, records):
    """Only independent, affirmed attributes may join two occurrences."""
    people = {m.ref: m for r in records for m in r.mentions}
    blocked = {p for rec in records for _, a, b, *_ in rec.constraints for p in (a, b)}
    attributes = defaultdict(set)
    for rec in records:
        for kind, ref, _, value, *_ in rec.claims:
            if kind in {"birth_date", "birth_place"}:
                attributes[ref].add((kind, value))
    bindings = {a: b for r in records for a, b in r.bindings.items()}
    groups = defaultdict(list)
    assigned = {}
    supplemental = {ref for rec in records for ref in rec.supplemental}
    for ref, m in people.items():
        if ref in supplemental:
            assigned[ref] = int(ref[1:])
            continue
        key = identity_key(m.name)
        prefix = folded(source[max(0, m.start - 80) : m.start])
        explicit = re.search(r"(?:тот же|та же|ранее упомянутый|ранее упомянутая)\s+$", prefix)
        matches = []
        possible_groups = groups[key]
        if ref in bindings and bindings[ref] in assigned:
            possible_groups = [
                group
                for group in groups[identity_key(people[bindings[ref]].name)]
                if bindings[ref] in group[1]
            ]
        if (
            explicit
            and records[0].revision >= 7
            and len(key) == 3
            and "." not in m.name
            and ref not in bindings
        ):
            # A full repeated name may change case. Include *all* compatible
            # clusters so an exact spelling cannot silently win a namesake tie.
            possible_groups = [
                group
                for words, cluster in groups.items()
                if len(words) == 3
                and (
                    words == key
                    or all(
                        actual in record_name_forms(expected)
                        for actual, expected in zip(key, words, strict=True)
                    )
                    or all(
                        expected in record_name_forms(actual)
                        for actual, expected in zip(key, words, strict=True)
                    )
                )
                for group in cluster
            ]
        if explicit and not possible_groups:
            # Partial forms and initials only resolve under an explicit identity cue.
            possible_groups = [
                group
                for words, cluster in groups.items()
                if len(words) == 3
                and len(key) <= 3
                and (
                    len(key) == 2
                    and all(
                        actual in record_name_forms(expected)
                        for actual, expected in zip(key, words[:2], strict=True)
                    )
                    or "." in m.name
                    and all(
                        word.startswith(initial.rstrip("."))
                        for initial, word in zip(
                            re.findall(r"[а-яё]+[.]?", folded(m.name)), words, strict=False
                        )
                    )
                    and folded(m.name).split()[-1] == words[-1]
                )
                for group in cluster
            ]
        for code, refs in possible_groups:
            if (ref not in bindings and blocked.intersection([ref, *refs])) or re.search(
                r"(?:другой|другая|тезка)\s+$", prefix
            ):
                continue
            old = set().union(*(attributes[x] for x in refs))
            new = attributes[ref]
            if any(k == j and a != b for k, a in old for j, b in new):
                continue
            if (
                bindings.get(ref) in refs
                or (explicit and not NEG.search(prefix.split(".")[-1]))
                or len(old & new) >= 2
            ):
                matches.append((code, refs))
        if len(matches) == 1:
            code, refs = matches[0]
            refs.append(ref)
        else:
            code = int(ref[1:])
            groups[key].append((code, [ref]))
        assigned[ref] = code
    return assigned


def canonical_mentions(records, ids):
    """Use one source address per resolved identity across extraction and replay."""
    first = {}
    for rec in records:
        for mention in rec.mentions:
            first.setdefault(ids[mention.ref], mention)
    return first


def grounded_events(source, records, ids, counts, bounds=None):
    rejected = set()
    inconsistent = set()
    dates = defaultdict(set)
    graph = defaultdict(set)
    ancestry = defaultdict(set)
    neural = bool(records and records[0].revision >= 4)
    strict_pairs = bool(records and records[0].revision >= 6)
    edges = []
    labels = {m.ref: identity_key(m.name) for rec in records for m in rec.mentions}
    veto = defaultdict(set)

    def variants_for(key):
        return tuple(record_name_forms(word) for word in key)

    forms_by_name = {key: variants_for(key) for key in set(labels.values())}

    modern = bool(records and records[0].revision >= 2)
    if modern:
        for record in records:
            if record.inconsistent_lifetimes:
                inconsistent.update(ids[ref] for ref in record.inconsistent_lifetimes)
            for k, ref, _, value, *_ in record.claims:
                if k == "birth_date":
                    dates[ids[ref], k].add(value)
            for k, one, two, *_ in record.constraints:
                if k == "no_parent":
                    veto["parent"].add((two, one))
                if k == "no_marriage":
                    veto["spouse"].update([(one, two), (two, one)])

    def denied(kind, a, b):
        for left, right in veto[kind]:
            if modern:
                if ids[a] == ids[left] and ids[b] == ids[right]:
                    return True
                if any(
                    dates[ids[u], "birth_date"]
                    and dates[ids[v], "birth_date"]
                    and dates[ids[u], "birth_date"].isdisjoint(dates[ids[v], "birth_date"])
                    for u, v in ((a, left), (b, right))
                ):
                    continue
                left, right = labels[left], labels[right]
            first, second = labels[a], labels[b]
            if all(
                len(x) == len(y)
                and all(f & g for f, g in zip(forms_by_name[x], forms_by_name[y], strict=True))
                for x, y in ((first, left), (second, right))
            ):
                return True
        return False

    for rec in records:
        for kind, a, b, *_ in rec.constraints:
            if modern:
                continue
            if kind == "no_parent":
                veto["parent"].add((labels[b], labels[a]))
                veto["parent"].add((labels[a], labels[b]))
            elif kind == "no_marriage":
                veto["spouse"].update([(labels[a], labels[b]), (labels[b], labels[a])])
            if kind == "no_parent":
                rejected.add(("parent", ids[b], ids[a]))
            if kind == "no_marriage":
                rejected.add(("spouse", *sorted([ids[a], ids[b]])))
        for kind, a, b, v, start, end in rec.claims:
            x, y = ids[a], ids.get(b)
            if kind in {"parent", "biological_parent"} and denied("parent", b, a):
                if not bounds or bounds[0] <= start < end <= bounds[1]:
                    counts["conflict"] += 1
                continue
            if (
                kind in {"spouse", "marriage_date"}
                or strict_pairs
                and kind in {"divorce", "divorce_date"}
            ) and denied("spouse", a, b):
                if not bounds or bounds[0] <= start < end <= bounds[1]:
                    counts["conflict"] += 1
                continue
            if kind in {"parent", "biological_parent", "adoptive_parent"}:
                x, y = y, x
                if kind != "adoptive_parent":
                    graph[x].add(y)
                if neural:
                    ancestry[x].add(y)
            if kind in {"spouse", "marriage_date"}:
                x, y = sorted((x, y))
            if kind in {"birth_date", "death_date"}:
                dates[x, kind].add(v)
            raw = source[start:end] if v else None
            if rec.revision >= 5 and kind in {"birth_place", "death_place"}:
                from genealogy_extraction.semantic_life import place_value

                v = place_value(raw, v)
            edges.append(Proof(x, kind, v, start, end, raw, y))

    def cycle(child, parent):
        todo = [parent]
        seen = set()
        while todo:
            current = todo.pop()
            if current == child:
                return True
            if current not in seen:
                seen.add(current)
                todo.extend(ancestry[current] if neural else graph[current])
        return False

    def definitely_after(a, b):
        # ISO year and month prefixes overlap a more precise date in that period.
        n = min(len(a), len(b))
        return a[:n] > b[:n]

    incompatible = set()
    if strict_pairs:
        # Batches and windows can partition two mutually exclusive roles.
        couples = {
            frozenset((p.subject, p.related))
            for p in edges
            if p.predicate in {"spouse", "marriage_date", "divorce", "divorce_date"}
        }
        incompatible = {
            frozenset((child, parent))
            for child, parents in ancestry.items()
            for parent in parents
            if frozenset((child, parent)) in couples
        }

    for proof in edges:
        if bounds and not bounds[0] <= proof.start < proof.end <= bounds[1]:
            continue
        x, k, y, _ = proof.key
        if (
            x == y
            or (incompatible and y is not None and frozenset((x, y)) in incompatible)
            or (x, k, y) in rejected
            or (k == "marriage_date" and ("spouse", x, y) in rejected)
            or (k, x, y) in rejected
        ):
            counts["conflict"] += 1
            continue
        if k in {"parent", "biological_parent", "adoptive_parent"}:
            if k != "adoptive_parent" and len(graph[x]) > 2 or cycle(x, y):
                counts["parent_conflict"] += 1
                continue
            if any(
                (len(a) == len(b) == 10 and a >= b) or (neural and definitely_after(a, b))
                for a in dates[y, "birth_date"]
                for b in dates[x, "birth_date"]
            ):
                counts["chronology"] += 1
                continue
        if (
            neural
            and k in {"marriage_date", "divorce_date"}
            and (
                any(
                    definitely_after(before, proof.value)
                    for person in (x, y)
                    for before in dates[person, "birth_date"]
                )
                or strict_pairs
                and any(
                    definitely_after(proof.value, after)
                    for person in (x, y)
                    for after in dates[person, "death_date"]
                )
            )
        ):
            counts["chronology"] += 1
            continue
        if k in {"birth_date", "death_date"} and (
            x in inconsistent
            or len(dates[x, k]) > 1
            or any(
                (definitely_after(a, b) if neural else a > b)
                for a in dates[x, "birth_date"]
                for b in dates[x, "death_date"]
            )
        ):
            counts["date_conflict"] += 1
            continue
        yield proof


def project(ground, source, records, low, high, ids, *, owner=None):
    from genealogy_extraction.semantic_grounding import Occurrence

    counts = Counter()
    # Candidate labels are untrusted even on replay. Recreate them from the frozen source.
    expected = {}
    for rec in records:
        used = {ref for row in rec.claims for ref in row[1:3]}
        for mention in rec.mentions:
            if mention.ref in rec.supplemental and mention.ref not in used:
                continue
            if low <= mention.start < mention.end <= high:
                expected.setdefault(ids[mention.ref], wire_name(mention.name))
    if {code: person.name for code, person in ground.people.items()} != expected:
        raise ValueError("Participant addresses differ from the frozen record")
    ground.proofs.clear()
    ground.anchors.clear()
    ground.observed.clear()
    ground.recovered.clear()
    for code, m in canonical_mentions(records, ids).items():
        if code not in ground.people:
            continue
        if records[0].revision >= 6:
            # The later local form may be abbreviated. Keep the name and span together.
            ground.people[code] = replace(ground.people[code], name=wire_name(m.name))
        single = frozenset({code})
        ground.anchors[code] = Occurrence(m.start, m.end, single, single)
        ground.observed.add(code)
    accepted = {}
    for proof in grounded_events(source, records, ids, counts, (low, high)):
        if owner is not None and proof.end <= owner:
            continue
        if proof.subject not in ground.anchors or (
            proof.related and proof.related not in ground.anchors
        ):
            counts["scope"] += 1
            continue
        ground.proofs[proof.key].append(proof)
        accepted.setdefault(proof.key, proof)
    ground.recovered.update(accepted)
    return list(accepted.values()), counts


def evidence_key(kind, claim):
    predicate, a, b, value, *_ = claim
    if kind == "parent" and predicate in {"parent", "biological_parent"}:
        return a, b
    if kind == "marriage" and predicate in {"spouse", "marriage_date"}:
        return (*sorted((a, b)), value)
    if kind == "event" and not b:
        return predicate, a, value
    return None


NEURAL_CONTINUATION = re.compile(
    r"\s*(?:их|его|ее|они|он[а]?|у (?:них|супругов|этой пары)|"
    r"дети|родители|отец|мать|сын|дочь|дата их|дата брака)\b",
    re.I,
)


def neural_boundary(text, offset, end):
    return not NEURAL_CONTINUATION.match(folded(text[offset : min(end, offset + 160)]))


def neural_split(text, window):
    from genealogy_extraction.semantic import Window

    # Preserve a directly referenced antecedent rather than cutting a child
    # list from its owner merely to satisfy the context limit.
    positions = [
        end
        for _, end in sentences(text, window.start, window.end)
        if end < window.end and neural_boundary(text, end, window.end)
    ]
    if not positions:
        return []
    midpoint = (window.start + window.end) // 2
    at = min(positions, key=lambda offset: abs(offset - midpoint))
    return [Window(window.start, at), Window(at, window.end)]


def invalid_name_diagnostics(rec, low, high, counts, issues):
    discarded = [(a, b) for a, b in rec.invalid_names if low < b and a < high]
    if discarded:
        counts["invalid_source_mentions"] += sum(low <= a < high for a, _ in discarded)
        issues.append(
            (
                "boundary",
                max(low, min(a for a, _ in discarded)),
                min(high, max(b for _, b in discarded)),
            )
        )


def schedule_records(page):
    from genealogy_extraction.semantic import Window

    limit = page.pool.config.window_max_chars or 3000
    # The neural-primary protocol sends all text and occurrence addresses;
    # cap the context independently from the legacy grammar's density.
    neural_primary = getattr(page, "v4_revision", 0) >= 8
    if neural_primary:
        context = min(e.context_tokens for e in page.pool.config.endpoints)
        limit = min(limit, 2000 if context >= 8192 else 1200)
    person_limit = (80 if context >= 8192 else 48) if neural_primary else 240
    for rec in page.records:
        if rec.end - rec.start <= limit and len(rec.mentions) <= person_limit:
            yield Window(rec.start, rec.end)
            continue
        ends = [
            b
            for _, b in sentences(page.text, rec.start, rec.end)
            if not neural_primary or neural_boundary(page.text, b, rec.end)
        ]
        cursor = rec.start
        while cursor < rec.end:
            stop = min(rec.end, cursor + limit)
            refs = [m for m in rec.mentions if cursor <= m.start < stop]
            if len(refs) > person_limit:
                stop = refs[person_limit].start
            if stop < rec.end:
                stop = max((b for b in ends if cursor < b <= stop), default=stop)
                inside = next((m for m in refs if cursor < m.start < stop < m.end), None)
                if inside:
                    stop = inside.start
            yield Window(cursor, stop)
            cursor = stop


def scoped_record(source, record, window):
    """Use only the current slice for generation. Keep document-global P addresses."""
    from genealogy_extraction.semantic_family import family_evidence
    from genealogy_extraction.semantic_proposals import gaps

    start, end = window.start, window.end
    if (start, end) == (record.start, record.end):
        return record
    local = Record(
        start, end, line_count=max(1, len(source[start:end].splitlines())), revision=record.revision
    )
    local.mentions = [m for m in record.mentions if start <= m.start < m.end <= end]
    local.dates = [d for d in record.dates if start <= d[0] < d[1] <= end]
    parse_record(source, local)
    family_evidence(source, local)
    gaps(local, source)
    verify_alternatives(source, local)
    # A truncated clause must never become an independent source of truth.
    local.claims = [f for f in record.claims if start <= f[-2] < f[-1] <= end]
    local.constraints = [f for f in record.constraints if start <= f[-2] < f[-1] <= end]
    local.alternatives = [f for f in record.alternatives if start <= f[-2] < f[-1] <= end]
    local.proposals = [f for f in record.proposals if start <= f[-2] < f[-1] <= end]
    for kind in SPECIALTIES:
        if any(evidence_key(kind, f) is not None for f in local.proposals):
            local.issues.add(kind)
    local.issues.intersection_update(record.issues)
    return local


def extract_unit(page, w):
    from genealogy_extraction.core import SemanticWindowState
    from genealogy_extraction.qwen import (
        QwenContextExceeded,
        QwenGenerationLimit,
        QwenInvalidOutput,
        QwenUnavailable,
    )
    from genealogy_extraction.semantic_pool import BudgetExceeded

    records = [rec for rec in page.records if rec.start < w.end and rec.end > w.start]
    people = {}
    counts = Counter()
    issues = []
    selections = []
    evidence = []
    technical = None
    from genealogy_extraction.semantic import MAX_SOURCE_CHARS

    context = w.start
    for original in records:
        invalid_name_diagnostics(original, w.start, w.end, counts, issues)
        rec = scoped_record(page.text, original, w)
        # Bind a composite CPU proof to the window containing its end exactly
        # once, even if its parent anchors precede the generation window.
        context = min([w.start, *(lo for *_, lo, hi in original.claims if w.start < hi <= w.end)])
        if (
            w.end - context > MAX_SOURCE_CHARS
            or sum(context <= m.start < w.end for m in original.mentions) > 250
        ):
            context = w.start
            issues.append(("boundary", w.start, w.end))
        if any(m.start < w.end < m.end for m in original.mentions):
            issues.append(("boundary", w.start, w.end))
        for m in original.mentions:
            if context <= m.start < m.end <= w.end:
                code = page.mapping[m.ref]
                people.setdefault(code, [code, wire_name(m.name), None, None])
        for kind in sorted(rec.issues):
            key = f"v4/{rec.start}/{rec.end}/{kind}"
            saved = page.completed_tasks.get(key)
            if saved is not None:
                counts.update(saved["counts"])
                selections.extend(saved.get("selections", []))
                evidence.extend(saved.get("evidence", []))
                if saved["review"]:
                    issues.append((kind, rec.start, rec.end))
                counts["restored"] += 1
                counts["submitted_chars"] = max(counts["submitted_chars"], rec.end - rec.start)
                continue
            minimum = 1 if kind == "event" else 2
            if len(rec.mentions) < minimum or len(rec.mentions) > 240:
                counts[f"{kind}_insufficient_context"] += 1
                issues.append((kind, rec.start, rec.end))
                continue
            local = Counter()
            launched = perf_counter()
            try:
                reply = page.pool.complete(
                    "",
                    None,
                    SemanticV4Reply,
                    window=[w.start, w.end],
                    retries=0,
                    wire_messages=[{"role": "user", "content": prompt(page.text, rec, kind)}],
                    repair_invalid=False,
                    max_output_tokens=None,
                )
            except QwenContextExceeded:
                technical = "context_limit"
                break
            except BudgetExceeded:
                technical = "window_limit"
                break
            except QwenUnavailable:
                technical = "unavailable"
                break
            except (QwenGenerationLimit, QwenInvalidOutput):
                local["malformed"] += 1
                reply = SemanticV4Reply(rows=[])
            counts["submitted_chars"] = max(counts["submitted_chars"], rec.end - rec.start)
            errors = ["rows: invalid_json"] if local["malformed"] else []
            rows = list(validate_rows(reply.rows, rec, kind, local, errors))
            before_repair = set(rows)
            pending = len(errors)
            # At most one syntax/reference correction. Valid siblings survive.
            if errors:
                try:
                    follow = page.pool.complete(
                        "",
                        None,
                        SemanticV4Reply,
                        window=[w.start, w.end],
                        retries=0,
                        wire_messages=[
                            {
                                "role": "user",
                                "content": prompt(page.text, rec, kind)
                                + "\nИсправь только указанные строки. Сохрани направление. Ошибки: "
                                + ", ".join(errors[:32]),
                            }
                        ],
                        repair_invalid=False,
                        max_output_tokens=None,
                    )
                except (
                    QwenContextExceeded,
                    QwenGenerationLimit,
                    QwenInvalidOutput,
                    BudgetExceeded,
                    QwenUnavailable,
                ):
                    local["correction_incomplete"] += 1
                else:
                    local["corrections"] += 1
                    extra = list(validate_rows(follow.rows, rec, kind, local))
                    local["duplicate"] += len(before_repair.intersection(extra))
                    rows = list(dict.fromkeys([*rows, *extra]))

            proven = {evidence_key(kind, f) for f in rec.claims}
            if kind == "constraint":
                proven = {tuple(c[:3]) for c in rec.constraints}
            proven.discard(None)
            from genealogy_extraction.semantic_proposals import omitted_slots, prove

            selected = []
            added = []
            repaired = 0
            for row in rows:
                supported = [
                    i for i, f in enumerate(rec.alternatives) if evidence_key(kind, f) == row
                ]
                if len(supported) == 1:
                    selected.append(
                        (rec.start, original.alternatives.index(rec.alternatives[supported[0]]))
                    )
                    local["selected"] += 1
                elif row in proven:
                    local["already_proven"] += 1
                elif (claim := prove(page.text, original, kind, row)) and (
                    rec.start <= claim[-2] < claim[-1] <= rec.end
                ):
                    if claim in added:
                        local["duplicate"] += 1
                        continue
                    added.append(claim)
                    local["new_evidence"] += 1
                else:
                    local["unsupported"] += 1
                    continue
                local["supported"] += 1
                if row not in before_repair and row not in proven:
                    repaired += 1
            local["repaired"] = min(repaired, pending)
            if pending and not repaired:
                local["no_progress"] += 1
            local["omitted"] = omitted_slots(page.text, rec, kind, [*rec.claims, *added])
            review = not local["supported"] or bool(
                local["omitted"] or local["unsupported"] or pending > repaired
            )
            evidence.extend(added)
            selections.extend(selected)
            if len(selected) < sum(evidence_key(kind, f) is not None for f in rec.alternatives):
                review = True
            local["specialty_ms"] = int((perf_counter() - launched) * 1000)
            # Count raw rows once, even when a correction repeats a valid sibling.
            local["rejected"] = local["considered"] - local["supported"] - local["duplicate"]
            local["review_needed"] = int(review)
            local.update({f"{kind}_{name}": value for name, value in local.items()})
            counts.update(local)
            if review:
                issues.append((kind, rec.start, rec.end))
            payload = dict(counts=dict(local), review=review, selections=selected, evidence=added)
            durable = page.pool.durable
            if durable:
                persist = getattr(durable, "save_specialty", None)
                if persist:
                    persist(key, payload)
                else:
                    # Private isolated Ledger implements the same row contract.
                    durable.save(
                        {key: dict(specialty=key, **payload)},
                        None,
                        dict(metrics={}, phase="extraction", splits=page.splits),
                    )
            page.completed_tasks[key] = payload
    list(
        grounded_events(
            page.text,
            apply_choices(page.records, selections, page.text, evidence, (w.start, w.end)),
            page.mapping,
            counts,
            (context, w.end),
        )
    )
    if any(counts[key] for key in ("parent_conflict", "date_conflict", "chronology", "conflict")):
        issues.append(("conflict", w.start, w.end))
    if not people and CUE.search(folded(page.text[w.start : w.end])):
        issues.append(("event", w.start, w.end))
    if technical:
        issues.append(("interrupted", w.start, w.end))
    if len(people) > 250:
        return "source_size"
    if len(selections) > 500 or len(evidence) > 500:
        issues.append(("boundary", w.start, w.end))
        selections = selections[:500]
    return SemanticWindowState(
        version="5",
        v4_revision=page.v4_revision,
        start=w.start,
        end=w.end,
        source_start=context,
        phase="extracted",
        candidates=dict(people=list(people.values()), parents=[], marriages=[], surname_changes=[]),
        v4_pause=technical,
        v4_selection=selections,
        v4_evidence=evidence[:500],
        v4_review=issues,
        v4_counts=dict(counts),
    )


def verify_alternatives(source, record):
    """Enumerate local interpretations that still require an independent reader."""
    for start, end in segments(source, record.start, record.end):
        clause = folded(source[start:end]).strip().strip(".!")
        if (
            NEG.search(clause)
            or (record.revision >= 2 and UNCERTAINTY.search(clause))
            or ARCHIVE.search(clause)
            or re.search("приемн|усынов|удочер|опекун|отчим|мачех|сводн|развод|растор", clause)
        ):
            continue
        people = [m for m in record.mentions if start <= m.start < m.end <= end]
        if len(people) == 2:
            a, b = people
            bridge = folded(source[a.end : b.start]).strip(" ,—–-:")
            if re.fullmatch(
                r"(?:приходится|доводится|является) (?:родным |родной )?(?:отцом|матерью)", bridge
            ):
                record.alternatives.append(("parent", a.ref, b.ref, None, start, end))
                record.issues.add("parent")
            if re.fullmatch(
                r"(?:приходится|доводится|является) (?:родным |родной )?(?:сыном|дочерью)", bridge
            ):
                record.alternatives.append(("parent", b.ref, a.ref, None, start, end))
                record.issues.add("parent")
            if re.fullmatch(
                r"(?:состоит|состоял|состояла) в (?:зарегистрированном )?браке с", bridge
            ):
                record.alternatives.append(("spouse", a.ref, b.ref, None, start, end))
                record.issues.add("marriage")
        if len(people) == 1:
            person = people[0]
            tail = source[person.end : end].strip(" ,.!—–-")
            if change := re.fullmatch(
                r"после (?:свадьбы|замужества|брака) (?:взяла|приняла) фамилию ([А-ЯЁ][а-яё-]+)",
                tail,
            ):
                record.alternatives.append(
                    ("married_surname", person.ref, None, change[1], start, end)
                )
                record.issues.add("event")
            if place := re.fullmatch(r"место (рождения|смерти)\s*[:—-]\s*([А-ЯЁ][а-яё-]+)", tail):
                predicate = "birth_place" if place[1] == "рождения" else "death_place"
                record.alternatives.append((predicate, person.ref, None, place[2], start, end))
                record.issues.add("event")


def apply_choices(
    records, selections, source=None, evidence=(), bounds=None, *, reviewed_relations=()
):
    """Reconstruct evidence from source grammar even for a persisted model selection."""
    from dataclasses import replace

    from genealogy_extraction.semantic_proposals import reconstruct

    if records and records[0].revision >= 4:
        from genealogy_extraction.semantic_v41 import selected_records

        return selected_records(
            source, records, selections, evidence, bounds, reviewed_relations=reviewed_relations
        )
    checked = reconstruct(source, records, evidence, bounds)
    choices = defaultdict(set)
    for start, number in selections:
        record = next((r for r in records if r.start <= start < r.end), None)
        if record is None or not 0 <= number < len(record.alternatives):
            raise ValueError("Invalid selected claim")
        lo, hi = record.alternatives[number][-2:]
        if bounds and (start != bounds[0] or not bounds[0] <= lo < hi <= bounds[1]):
            raise ValueError("Out-of-window alternative")
        choices[record.start].add(number)
    result = []
    for rec in records:
        extra = [event for i, event in enumerate(rec.alternatives) if i in choices[rec.start]]
        result.append(replace(rec, claims=rec.claims + extra + checked.get(rec.start, [])))
    return result
