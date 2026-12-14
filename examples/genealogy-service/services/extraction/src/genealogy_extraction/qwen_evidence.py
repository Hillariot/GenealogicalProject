"""Evidence checks for a single source record, without identity or kinship inference."""

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

from genealogy_extraction.core import SourceRef, Uncertain
from genealogy_extraction.evidence_values import (
    name_spans,
    source_view,
    temporal_evidence,
    temporal_matches,
)
from genealogy_extraction.records import numeric_age_cell
from genealogy_extraction.source_text import historical_shadow
from genealogy_extraction.source_values import UNKNOWN

RELATIONS = {
    "father",
    "mother",
    "parent",
    "child",
    "spouse",
    "sibling",
    "godparent",
    "witness",
    "guarantor",
    "other_kinship",
    "adoptive_parent",
    "adoptive_child",
}
NAME_FIELDS = {"given_name", "patronymic", "surname"}
SURNAME_HISTORY = {"maiden_surname", "married_surname"}
SURNAME_TOKEN = r"[А-ЯЁѢІѲѴ][а-яёѣіѳѵ]+(?:-[А-ЯЁѢІѲѴ][а-яёѣіѳѵ]+)*"
EVENT_ROLES = {
    "birth_date": {"child"},
    "baptism_date": {"child"},
    "death_date": {"deceased"},
    "burial_date": {"deceased"},
    "marriage_date": {"groom", "bride"},
}
DATE_CUES = re.compile(
    r"(?P<birth_date>\b(?:дата рождения|родилс[яѧ]|родилась|рожден[ао]?|родивш(?:ий|ая)ся)\b|\bг\.\s*р\.)"
    r"|(?P<baptism_date>\b(?:дата крещения|крещение|крещен[ао]?|крестили)\b)"
    r"|(?P<marriage_date>\b(?:дата брака|брак(?: заключен)?|венчани[ея]|венчаны|обвенчаны|"
    r"женился|вышла замуж|поженились)\b)"
    r"|(?P<death_date>\b(?:дата смерти|умер(?:ла)?|скончал(?:ся|ась)|умерш(?:ий|ая)|смерть)\b)"
    r"|(?P<burial_date>\b(?:дата погребения|погребен[ао]?|погребение|похоронен[ао]?|похороны)\b)"
    r"|(?P<document_date>\b(?:дата документа|составлен[ао]?|запись от)\b)",
    re.I,
)
ROLE_WORDS = {
    "father": r"отец|отца|отцом",
    "mother": r"мать|матери|матерью",
    "parent": r"родител[ьи]|родителя",
    "child": r"младенец|младеница|ребенок|родившийся|родившаяся",
    "groom": r"жених",
    "bride": r"невеста",
    "deceased": r"умерший|умершая",
    "godparent": r"крестн(?:ый|ая|ые)|восприемник(?:и|а|ницы)?",
    "witness": r"свидетел[ьи]|свидетельница",
    "guarantor": r"поручител[ьи]|поручительница",
    "head": r"глава двора|хозяин",
    "wife": r"жена|супруга",
    "husband": r"муж|супруг",
    "son": r"сын",
    "daughter": r"дочь",
    "brother": r"брат",
    "sister": r"сестра",
    "widow": r"вдова",
    "widower": r"вдовец",
}
ROLE_LABEL = re.compile(
    r"^\s*(?:\d+[.):]\s*)?(?:"
    + "|".join(f"(?P<{key}>{terms})" for key, terms in ROLE_WORDS.items())
    + r")\b",
    re.I,
)
FIELD_BREAK = re.compile(
    r"[;\r\n]+|,[ \t]+а[ \t]+(?=по[ \t]+(?:жених[еуѣ]|нев[еѣ]ст[еѣ])\b)"
    r"|(?<=\.)[ \t]+(?=(?:жених|невеста|родители|кр[еёѣ]стные|свидетели|поручители)\b)",
    re.I,
)
# Separate prose sentences without splitting initials or common one-letter abbreviations.
PROSE_BREAK = re.compile(
    r"(?i:"
    + FIELD_BREAK.pattern
    + r")|(?<=[а-яё]{2}\.)(?<!(?i:урожд)\.)[ \t]+(?=[А-ЯЁ])|(?<=[!?…])[ \t]+"
)
NEGATED = re.compile(
    r"\b(?:предположительно|возможно|вероятно|якобы|со слов исследователя|"
    r"не\s+(?:был[аи]?\s+)?(?:отец|отцом|мать|матерью|супруг\w*|брат\w*|"
    r"родил\w*|умер\w*|крещен\w*|венчан\w*|женат\w*|состоит))\b"
)
SOCIAL = {"godparent", "guarantor", "witness"}
LINK = {
    "father": r"отец|отцом",
    "mother": r"мать|матерью",
    "parent": r"родитель|отец|мать|сын|дочь",
    "child": r"сын|дочь|ребенок|отец|мать|родитель",
    "spouse": (
        r"(?:(?:и\s+)?(?:законн(?:ая|ый)\s+)?(?:его\s+|ее\s+)?)?"
        r"(?:жена|муж|супруга?|вдова|вдовец)|женился на|вышла замуж за|вступил[аи]? в брак с"
    ),
    "sibling": r"брат|сестра",
    "other_kinship": r"дед|бабушка|внук|внучка|дядя|тетя|племянник|племянница",
}
DESCENDANT = re.compile(r"\b(?:сын|дочь)\b")
MALE_LABEL = re.compile(r"\b(?:крестьянина|мещанина|купца|дворянина|солдата|отца)\b")
SIDE = re.compile(r"\bпо\s+(женихе|жениху|невесте)\b")
ROLE_PREFIX = {
    "groom": r"(?:вдовец|холостой)?",
    "bride": r"(?:девица|вдова)?",
}
ATTRIBUTES = {
    "sex": r"пол",
    "occupation": r"занятие|профессия|ремесло|служит",
    "social_status": r"сословие|социальный статус",
    "residence": r"место жительства|прожива(?:ет|л|ла)|жител[ья]",
    "birth_place": r"место рождения|родил(?:ся|ась) в",
    "origin_place": r"место происхождения|урожен(?:ец|ка)",
    "marriage_place": r"место брака|венчани[ея] в",
    "death_place": r"место смерти|умер(?:ла)? в|скончал(?:ся|ась) в",
    "baptism_place": r"место крещения|крещен[ао]? в",
    "burial_place": r"место погребения|погребен[ао]? в|похоронен[ао]? в",
    "archive_reference": r"архивный шифр|архивная ссылка",
    "source_reference": r"ссылка на источник|источник",
}
AGE_PREVIOUS = re.compile(r"\b(?:предыдущей|прежней)\s+ревизии\b")
AGE_PREFIX = re.compile(
    r"(?:возраст(?:\s+по\s+(?:предыдущей|прежней|нынешней|настоящей)\s+ревизии)?"
    r"|по\s+(?:предыдущей|прежней|нынешней|настоящей)\s+ревизии|в возрасте)?"
)


class EvidenceError(ValueError):
    """A bounded, source-free diagnostic suitable for a repair prompt."""


@dataclass(frozen=True)
class Field:
    start: int
    end: int
    text: str
    shadow: str
    offsets: list[tuple[int, int]]
    column: str | None

    def absolute(self, low, high):
        return self.start + self.offsets[low][0], self.start + self.offsets[high - 1][1]


@dataclass(frozen=True)
class Role:
    value: str
    start: int
    end: int


def source_ref(request, quote):
    return SourceRef(
        source_id=request.source_id,
        document_id=request.document_id,
        page_id=request.page_id,
        quote=quote,
    )


def source_quote(text, ranges, quote):
    match = None
    for start, end in ranges:
        offset = text.find(quote, start, end)
        if offset < 0:
            continue
        if match is not None or text.find(quote, offset + 1, end) >= 0:
            raise EvidenceError("Цитата неоднозначна в этой записи")
        match = offset
    if match is None or not quote.strip():
        raise EvidenceError("Дословная цитата отсутствует в этой записи")
    return match


def _literal(text, value):
    if not value.strip():
        return None
    matches = list(re.finditer(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text))
    return matches[0] if len(matches) == 1 else None


def _fields(request, unit):
    boundaries = PROSE_BREAK if unit.part is None else FIELD_BREAK
    for low, high in unit.ranges:
        # Field boundaries never join non-contiguous OCR columns.
        start = low
        for separator in [*boundaries.finditer(request.text, low, high), None]:
            end = separator.start() if separator else high
            if request.text[start:end].strip():
                text = request.text[start:end]
                shadow, offsets = historical_shadow(text)
                column = (
                    next(
                        (
                            line.column
                            for line in unit.part.lines
                            if line.column and line.start <= start < line.end
                        ),
                        None,
                    )
                    if unit.part
                    else None
                )
                yield Field(start, end, text, shadow.lower().replace("ё", "е"), offsets, column)
            if separator:
                start = separator.end()


def _clear_name_gap(text):
    text = DATE_CUES.sub("", source_view(text))
    for start, end, _ in reversed(list(temporal_evidence(text))):
        text = text[:start] + text[end:]
    return text.strip(" \t()—–-.,") in {"", "в", "и", "младенец", "младеница"}


class RecordProof:
    def __init__(self, request, unit, spans):
        self.text = request.text
        self.ranges = unit.ranges
        self.part = unit.part
        self.kind = unit.part.kind if unit.part else None
        self.spans = spans
        self.fields = list(_fields(request, unit))
        self.roles = defaultdict(dict)
        previous = None
        for field in self.fields:
            self._assign_roles(field, previous)
            previous = field

    def _members(self, field):
        return sorted(
            (
                span
                for span in self.spans.values()
                if field.start <= span.start < span.end <= field.end
            ),
            key=lambda span: span.start,
        )

    def _field_for(self, start, end):
        return next(
            (field for field in self.fields if field.start <= start < end <= field.end), None
        )

    def _listed_members(self, members):
        # A person's relative mentioned inside a list is not automatically another
        # witness/parent in that list. Keep the unresolved tail for source review.
        for index in range(1, len(members)):
            gap = source_view(self.text[members[index - 1].end : members[index].start])
            if re.search(
                r"\b(?:сын|дочь|отец|отца|мать|матери|брат|брата|сестра|сестры|внук|внучка|дед|бабушка)\b",
                gap,
            ):
                return members[:index]
        return members

    def _event_owner(self, field, cue):
        low, high = field.absolute(cue.start(), cue.end())
        members = self._members(field)
        before = [span for span in members if span.end <= low]
        after = [span for span in members if span.start >= high]
        anchors = []
        if before and _clear_name_gap(self.text[before[-1].end : low]):
            anchors.append(before[-1].entity_id)
        if after and _clear_name_gap(self.text[high : after[0].start]):
            anchors.append(after[0].entity_id)
        if not anchors and before and cue.lastgroup == "birth_date":
            # A birth year in parentheses is commonly appended to the spouse description.
            # Bind it only to the latest named participant with an explicit spouse role.
            member = before[-1]
            if (
                {"groom", "bride"} & self.roles[member.entity_id].keys()
                and re.search(r"\(\s*\d{4}\s+г\.\s*р\.\s*\)", field.shadow)
                and re.fullmatch(r"г\.\s*р\.", cue.group())
            ):
                year = re.search(r"\(\s*\d{4}\s*$", self.text[member.end : low])
                suffix = self.text[high : field.end]
                if year and re.match(r"\s*\)", suffix):
                    anchors.append(member.entity_id)
        return anchors[0] if len(anchors) == 1 else None

    def _assign_roles(self, field, previous):
        members = self._members(field)
        if not members or NEGATED.search(field.shadow):
            return
        if field.column in ROLE_WORDS:
            # The aligned native header is preserved in HistoricalRecord evidence.
            role = field.column
            for member in (
                self._listed_members(members)
                if role in SOCIAL
                else members[:1]
                if len(members) == 1
                else ()
            ):
                self.roles[member.entity_id][role] = None
            return
        if label := ROLE_LABEL.match(field.shadow):
            role = label.lastgroup
            low, high = field.absolute(*label.span(role))
            proof = Role(role, low, high)
            if role in SOCIAL or role == "parent":
                members = self._listed_members(members)
                for member in self._listed_members(members):
                    self.roles[member.entity_id][role] = proof
                if role == "parent" and (wife := re.search(r"\b(?:жена|супруга)\b", field.shadow)):
                    low, high = field.absolute(*wife.span())
                    before = [m for m in members if m.end <= low]
                    after = [m for m in members if m.start >= high]
                    if len(before) == len(after) == 1:
                        self.roles[before[0].entity_id]["father"] = proof
                        self.roles[after[0].entity_id]["mother"] = Role("mother", low, high)
                return
            if role == "groom" and (kin := DESCENDANT.search(field.shadow, label.end())):
                high = field.absolute(*kin.span())[1]
            owners = [span for span in members if span.start >= high]
            if owners and (role in ROLE_PREFIX or len(owners) == 1):
                gap = source_view(self.text[high : owners[0].start]).strip(" \t:—–-,")
                if re.fullmatch(ROLE_PREFIX.get(role, ""), gap):
                    self.roles[owners[0].entity_id][role] = proof
            return
        if previous and (side := SIDE.match(field.shadow.lstrip())):
            previous_label = ROLE_LABEL.match(previous.shadow)
            gap = source_view(self.text[previous.end : field.start])
            if (
                previous_label
                and previous_label.lastgroup in SOCIAL
                and SIDE.search(previous.shadow)
                and not NEGATED.search(previous.shadow)
                and re.fullmatch(r"(?:[;\s]+|,\s+а\s+)", gap)
                and previous.column == field.column
            ):
                leading = len(field.shadow) - len(field.shadow.lstrip())
                low, high = field.absolute(leading + side.start(), leading + side.end())
                role = previous_label.lastgroup
                for member in members:
                    self.roles[member.entity_id][role] = Role(role, low, high)
                return
        for cue in DATE_CUES.finditer(field.shadow):
            roles = EVENT_ROLES.get(cue.lastgroup, set())
            if len(roles) != 1 or not (owner := self._event_owner(field, cue)):
                continue
            role = next(iter(roles))
            low, high = field.absolute(*cue.span())
            self.roles[owner][role] = Role(role, low, high)

    def _unique_role(self, person, role):
        return (
            role in self.roles[person.id]
            and sum(role in values for values in self.roles.values()) == 1
        )

    def _header_event(self, field, predicate, cue, start, end, person):
        if self.kind not in {"birth", "marriage", "death"} or not EVENT_ROLES.get(predicate):
            return False
        if (
            predicate
            not in {
                "birth": {"birth_date", "baptism_date"},
                "marriage": {"marriage_date"},
                "death": {"death_date", "burial_date"},
            }[self.kind]
        ):
            return False
        if field.column != predicate:
            low, high = field.absolute(*cue.span())
            covered = sorted([(start, end), (low, high)])
            prefix, suffix = covered
            leftover = (
                self.text[field.start : prefix[0]]
                + self.text[prefix[1] : suffix[0]]
                + self.text[suffix[1] : field.end]
            )
            if leftover.strip(" .,:—-\t"):
                return False
        return any(self._unique_role(person, role) for role in EVENT_ROLES[predicate])

    def _column_age(self, item, person, start, end):
        if self.kind != "household":
            return None
        span = self.spans[person.id]
        name_line = next(
            (line for line in self.part.lines if line.start <= span.start < span.end <= line.end),
            None,
        )
        if not name_line or not name_line.row or not name_line.column:
            return None
        sex, _, names = name_line.column.partition("_")
        if sex not in {"male", "female"} or names not in {"names", "names_with_age"}:
            return None
        same_row = [
            line
            for line in self.part.lines
            if line.column == name_line.column and line.row == name_line.row
        ]
        field = self._field_for(span.start, span.end)
        if len(same_row) != 1 or not field or len(self._members(field)) != 1:
            return None
        column = f"{sex}_age_" + ("previous" if item.predicate == "age_previous" else "current")
        cells = [
            line for line in self.part.lines if line.row == name_line.row and line.column == column
        ]
        if len(cells) != 1:
            return None
        cell = cells[0]
        match = numeric_age_cell(self.text, self.part, cell, historical_shadow)
        if not match or match[1] != cell.row or not cell.start <= start < end <= cell.end:
            return None
        _, offsets = historical_shadow(self.text[cell.start : cell.end])
        low = cell.start + offsets[match.start(2)][0]
        high = cell.start + offsets[match.end(2) - 1][1]
        number = self.text[low:high]
        if not start <= low < high <= end:
            return None
        value = Uncertain(
            value=number + " лет" if number.isdecimal() else None,
            original=number,
            precision="exact" if number.isdecimal() else "unknown",
        )
        if not temporal_matches(value, item.value, age=True):
            return None
        return value, cell.start, cell.end

    def _temporal(self, item, person, start, end, *, age=False):
        if age and (cell := self._column_age(item, person, start, end)):
            return cell
        options = []
        for low, high, value in temporal_evidence(self.text[start:end], age=age):
            if not temporal_matches(value, item.value, age=age):
                continue
            low, high = start + low, start + high
            field = self._field_for(low, high)
            if field is None or NEGATED.search(field.shadow):
                continue
            # Re-read the complete field so a short quote cannot conceal a range,
            # an uncertainty qualifier, or the rest of a numeric date.
            candidates = [
                (field.start + a, field.start + b, temporal)
                for a, b, temporal in temporal_evidence(field.text, age=age)
                if field.start + a <= low < high <= field.start + b
                and temporal_matches(temporal, item.value, age=age)
            ]
            if len(candidates) != 1:
                continue
            low, high, value = candidates[0]
            if age:
                owners = [span for span in self._members(field) if span.end <= low]
                if not owners or owners[-1].entity_id != person.id:
                    continue
                anchor = owners[-1].end
                previous_values = list(temporal_evidence(self.text[anchor:low], age=True))
                qualifier_start = anchor + previous_values[-1][1] if previous_values else anchor
                qualifier = source_view(self.text[qualifier_start:low]).strip(" \t,:()—–-")
                previous = bool(AGE_PREVIOUS.search(qualifier))
                if (
                    previous != (item.predicate == "age_previous")
                    or not AGE_PREFIX.fullmatch(qualifier)
                    or (previous_values and not qualifier)
                ):
                    continue
            else:
                distances = []
                for mark in DATE_CUES.finditer(field.shadow):
                    a, b = field.absolute(*mark.span())
                    distances.append((min(abs(a - high), abs(b - low)), mark))
                distances.sort(key=lambda pair: pair[0])
                cue = distances[0][1] if distances else None
                if (
                    len(distances) > 1
                    and distances[0][0] == distances[1][0]
                    and cue.lastgroup != distances[1][1].lastgroup
                ):
                    continue
                if cue is not None and cue.lastgroup != item.predicate:
                    continue
                if cue is None and field.column != item.predicate:
                    continue
                owner = self._event_owner(field, cue) if cue is not None else None
                if owner != person.id and (
                    owner is not None
                    or not self._header_event(field, item.predicate, cue, low, high, person)
                ):
                    continue
            options.append((value, field.start, field.end))
        if len(options) != 1:
            raise EvidenceError("Укажите одну исходную дату или возраст с событием и участником")
        value, low, high = options[0]
        return value, min(start, low), max(end, high)

    def _birth_prose(self, field, child, adult, quote_start, quote_end):
        # “У А [и Б] родился ребёнок В” names parent(s), not their sex.
        if not quote_start <= adult.start < adult.end <= child.start < child.end <= quote_end:
            return False
        previous = [
            span
            for span in self._members(field)
            if quote_start <= span.start < span.end <= child.start
        ]
        if adult not in previous or len(previous) not in {1, 2}:
            return False
        first, last = previous[0], previous[-1]
        if len(previous) == 2 and not (
            first.end <= last.start
            and source_view(self.text[first.end : last.start]).strip() == "и"
        ):
            return False
        intro = r"\s*(?:в\s+\d{4}\s+году\s+)?у\s+"
        if not re.fullmatch(
            intro, source_view(self.text[field.start : first.start])
        ) or not re.fullmatch(intro, source_view(self.text[quote_start : first.start])):
            return False
        return bool(
            re.fullmatch(
                r"\s+родил(?:ся|ась)\s+(?:(?:сын|дочь|ребенок)\s+)?",
                source_view(self.text[last.end : child.start]),
            )
        )

    def _related(self, predicate, subject, target, quote_start, quote_end):
        s, t = self.spans[subject.id], self.spans[target.id]
        target_field = self._field_for(t.start, t.end)
        if target_field is None or NEGATED.search(target_field.shadow):
            return False
        target_roles = self.roles[target.id]
        if predicate in {"father", "mother", "parent", "child"} and re.search(
            r"\b(?:приемн\w*|усынов\w*|удочер\w*)\b", target_field.shadow
        ):
            return False
        if self.part and predicate in SOCIAL and predicate in target_roles:
            side = SIDE.search(target_field.shadow)
            if side or self.kind == "marriage":
                return bool(
                    side
                    and self._unique_role(subject, "bride" if side[1] == "невесте" else "groom")
                )
            return (
                predicate == "godparent"
                and self.kind == "birth"
                and self._unique_role(subject, "child")
            )
        if self.kind == "birth" and predicate in {"father", "mother", "parent"}:
            if self._unique_role(subject, "child") and (
                predicate in target_roles
                or (predicate == "parent" and {"father", "mother"} & target_roles.keys())
            ):
                return True
        if self.kind == "marriage" and predicate == "spouse":
            if any(
                self._unique_role(subject, a) and self._unique_role(target, b)
                for a, b in (("groom", "bride"), ("bride", "groom"))
            ):
                return True
        left, right = sorted((s, t), key=lambda span: span.start)
        field = self._field_for(left.start, right.end)
        if left.end > right.start or field is None:
            return False
        gap = source_view(self.text[left.end : right.start])
        between = gap.strip(" —-–:,")
        if NEGATED.search(field.shadow):
            return False
        if self.kind is None:
            if "?" in field.text or re.search(
                r"\b(?:неизвестно|спорно|сомнительно|вряд ли|не факт|может быть)\b", field.shadow
            ):
                return False
            if predicate in {"parent", "child"}:
                child = s if predicate == "parent" else t
                adult = t if predicate == "parent" else s
                if self._birth_prose(field, child, adult, quote_start, quote_end):
                    return True
                if (
                    child == left
                    and quote_start <= left.start < right.end <= quote_end
                    and re.fullmatch(r"родил(?:ся|ась) у", between)
                    and re.fullmatch(r"[ \t]*[.!]?[ \t]*", self.text[right.end : field.end])
                ):
                    return True
            # In prose “А — отец Б” makes А the parent; the historical
            # “А, отец: Б” convention makes Б the parent. Do not mix directions.
            parent = re.fullmatch(
                r"\s*[—–-]\s*(отец|мать|родитель)\s+|"
                r"\s+(?:является|был|была)\s+(отцом|матерью|родителем)\s+",
                gap,
            )
            if parent and predicate in {"father", "mother", "parent", "child"}:
                role = parent[1] or parent[2]
                proved = (
                    "father"
                    if role in {"отец", "отцом"}
                    else "mother"
                    if role in {"мать", "матерью"}
                    else "parent"
                )
                if not quote_start <= left.start < right.end <= quote_end:
                    return False
                if predicate == "child":
                    return subject.id == left.entity_id
                return target.id == left.entity_id and predicate in {proved, "parent"}
            if predicate == "spouse" and quote_start <= left.start < right.end <= quote_end:
                if re.fullmatch(
                    r"(?:(?:был )?женат на|(?:была )?замужем за|состоял[аи]? в браке с)", between
                ):
                    return True
                if between == "и":
                    tail = source_view(self.text[right.end : field.end])
                    wedding = re.match(
                        r"[ \t]+(?:поженились|вступили в брак)(?=[ \t]*[.!?]|\s*$)", tail
                    )
                    if wedding and right.end + wedding.end() <= quote_end and "?" not in tail:
                        return True
        if predicate in {"adoptive_parent", "adoptive_child"}:
            parent_first = re.fullmatch(
                r"усыновил[аи]?|удочерил[аи]?|приемный отец|приемная мать|усыновитель|усыновительница",
                between,
            )
            child_first = re.fullmatch(
                r"приемный сын|приемная дочь|усыновленный сын|удочеренная дочь", between
            )
            if not (parent_first or child_first):
                return False
            child_id = right.entity_id if parent_first else left.entity_id
            return (
                (subject.id == child_id)
                if predicate == "adoptive_parent"
                else (target.id == child_id)
            )
        connector = LINK.get(predicate)
        if connector and re.fullmatch(connector, between):
            if predicate in {"spouse", "sibling", "other_kinship"}:
                return True
            if predicate == "child":
                return (
                    (right.entity_id == subject.id)
                    if re.fullmatch(r"сын|дочь|ребенок", between)
                    else (left.entity_id == subject.id)
                )
            if predicate == "parent" and DESCENDANT.fullmatch(between):
                return left.entity_id == subject.id
            return left.entity_id == target.id
        if self.kind == "marriage" and predicate in {"father", "parent"}:
            male_title = MALE_LABEL.search(source_view(self.text[field.start : t.start]))
            if (
                self._unique_role(subject, "groom")
                and t.end <= s.start
                and DESCENDANT.fullmatch(between)
            ):
                return predicate == "parent" or bool(male_title)
            if self._unique_role(subject, "bride") and s.end <= t.start:
                after = source_view(self.text[t.end : field.end]).lstrip(" ,—-")
                return bool(DESCENDANT.match(after)) and (predicate == "parent" or bool(male_title))
        return False

    def _surname_history(self, item, span, start, end):
        # Explicit alias assertion only; a wedding alone does not change a name.
        field = self._field_for(start, end)
        if (
            field is None
            or NEGATED.search(field.shadow)
            or not start <= span.start < span.end <= end
        ):
            raise EvidenceError("Фамилия должна быть явно отнесена к этому участнику")
        # A quote must not trim away a negation or question in its own sentence.
        sentence_prefix = re.split(r"[.!?]", self.text[field.start : span.start])[-1]
        prefix = source_view(sentence_prefix).strip()
        head = source_view(self.text[start : span.start]).strip(" ,")
        gap = self.text[span.end : end].strip()
        value = re.search(rf"(?<![А-ЯЁа-яё-])({SURNAME_TOKEN})[). \t]*$", gap)
        if not value or source_view(value[1]) != source_view(item.value):
            raise EvidenceError("Укажите дословную фамилию из источника")
        marker = source_view(gap[: value.start()].strip(" ,:—–-"))
        marker = marker.strip(" ()")
        prior = r"до (?:брака|замужества|свадьбы)"
        after = r"(?:после (?:брака|замужества|свадьбы)|в браке)"
        if "?" in field.text or re.search(
            r"\b(?:не|неизвестно|спорно|сомнительно|вряд ли|может быть)\b", field.shadow
        ):
            raise EvidenceError("Смена фамилии не утверждается однозначно")
        if item.predicate == "maiden_surname":
            valid = (
                marker in {"урожденная", "урожд.", "девичья фамилия", "в девичестве"}
                or re.fullmatch(prior + r" носила фамилию", marker)
                or re.fullmatch(prior, head)
                and head == prefix.strip(" ,")
                and marker == "носила фамилию"
            )
        else:
            valid = (
                marker in {"в замужестве", "фамилия в браке"}
                or re.fullmatch(r"принял[а]? фамилию|сменил[а]? фамилию на", marker)
                or re.fullmatch(after + r" (?:носил[а]?|стал[а]? носить) фамилию", marker)
                or re.fullmatch(after, head)
                and head == prefix.strip(" ,")
                and re.fullmatch(r"(?:носил[а]?|стал[а]? носить) фамилию", marker)
            )
        if not valid or (head and head != prefix.strip(" ,")):
            raise EvidenceError("В источнике нет явного указания вида фамилии")
        return Uncertain(value=value[1], original=value[1], precision="exact"), start, end

    def verify(self, item, person, related, start, end):
        quote = self.text[start:end]
        span = self.spans[person.id]
        if related:
            target = self.spans[related.id]
            if not start <= target.start < target.end <= end or not list(
                name_spans(related.original_text, item.value)
            ):
                raise EvidenceError("Цитата должна содержать имя указанного второго участника")
            if not self._related(item.predicate, person, related, start, end):
                raise EvidenceError("Нет явного подтверждения вида связи для обоих участников")
            field = self._field_for(target.start, target.end)
            label = self.roles[related.id].get(item.predicate)
            if self._field_for(span.start, span.end) == field:
                low, high = min(start, span.start), max(end, span.end)
                if self.kind == "marriage" and item.predicate in {"father", "parent"}:
                    low, high = min(low, field.start), max(high, field.end)
            elif label and start <= label.start < label.end <= end:
                low, high = start, end
            else:
                # Independent column/role evidence remains in HistoricalRecord.
                low, high = min(start, field.start), max(end, field.end)
            return (
                Uncertain(
                    value=related.original_text, original=related.original_text, precision="exact"
                ),
                low,
                high,
            )
        if item.predicate in SURNAME_HISTORY:
            return self._surname_history(item, span, start, end)
        if item.predicate in NAME_FIELDS:
            matches = list(name_spans(person.original_text, item.value))
            if len(matches) != 1:
                raise EvidenceError("Компонент имени отсутствует у данного упоминания")
            low, high = (span.start + offset for offset in matches[0])
            if not start <= low < high <= end:
                raise EvidenceError("Компонент имени должен находиться в цитате")
            raw = self.text[low:high]
            return Uncertain(value=raw, original=raw, precision="exact"), start, end
        if item.predicate.endswith("_date") or item.predicate in {"age", "age_previous"}:
            return self._temporal(
                item, person, start, end, age=not item.predicate.endswith("_date")
            )
        if item.predicate == "record_role":
            field = self._field_for(span.start, span.end)
            if field is None:
                raise EvidenceError("Роль должна относиться к названному участнику этой записи")
            for role, proof in self.roles[person.id].items():
                raw = self.text[proof.start : proof.end] if proof else role
                if source_view(item.value) in {role, source_view(raw)} and (
                    start <= span.start < span.end <= end
                    or proof
                    and start <= proof.start < proof.end <= end
                ):
                    return (
                        Uncertain(value=role, original=raw, precision="exact"),
                        min(start, field.start),
                        max(end, field.end),
                    )
            raise EvidenceError("Указанная роль не подтверждается текстом для этого имени")
        if not (match := _literal(quote, item.value)):
            raise EvidenceError("Укажите полное дословное значение из цитаты")
        field = self._field_for(start + match.start(), start + match.end())
        value_start = start + match.start()
        # A labeled event-place field can belong to the unique primary participant
        # of this explicit record, just like its date. Never apply this to ages,
        # sex or social status, whose owner may be another participant.
        event = item.predicate.removesuffix("_place") + "_date"
        if (
            field is not None
            and item.predicate.endswith("_place")
            and not self._members(field)
            and not NEGATED.search(field.shadow)
            and any(self._unique_role(person, role) for role in EVENT_ROLES.get(event, ()))
            and event
            in {
                "birth": {"birth_date", "baptism_date"},
                "marriage": {"marriage_date"},
                "death": {"death_date", "burial_date"},
            }.get(self.kind, set())
            and re.fullmatch(
                r"(?:" + ATTRIBUTES[item.predicate] + r")",
                source_view(self.text[field.start : value_start]).strip(" \t,:—–-"),
            )
            and not self.text[start + match.end() : field.end].strip(" .\t")
        ):
            unknown = bool(UNKNOWN.fullmatch(source_view(item.value)))
            return (
                Uncertain(
                    value=None if unknown else item.value,
                    original=item.value,
                    precision="unknown" if unknown else "exact",
                ),
                min(start, field.start),
                max(end, field.end),
            )
        if (
            field is None
            or not field.start <= span.start < span.end <= value_start
            or NEGATED.search(field.shadow)
        ):
            raise EvidenceError("Значение должно находиться в высказывании о данном участнике")
        gap = source_view(self.text[span.end : value_start]).strip(" \t,:()—–-")
        if not re.fullmatch(r"(?:" + ATTRIBUTES[item.predicate] + r")(?: в| из)?", gap):
            raise EvidenceError("Укажите явное поле со значением для данного участника")
        if UNKNOWN.fullmatch(source_view(item.value)):
            return Uncertain(value=None, original=item.value, precision="unknown"), start, end
        return (
            Uncertain(value=item.value, original=item.value, precision="exact"),
            min(start, span.start),
            max(end, span.end),
        )


def link_conflicting_values(facts):
    groups = defaultdict(list)
    for fact in facts:
        # A participant may marry more than once. Without event identity,
        # different marriage dates are alternatives, not a proven contradiction.
        if fact.predicate == "marriage_date":
            continue
        if (
            fact.predicate.endswith("_date")
            or fact.predicate
            in {"age", "age_previous", "sex", "birth_place", "death_place", "burial_place"}
        ) and (fact.value.precision == "exact" and fact.value.value):
            groups[fact.subject_id, fact.predicate].append(fact)
    for group in groups.values():
        for left, right in combinations(group, 2):
            a, b = left.value.value, right.value.value
            if left.predicate.endswith("_date"):
                if not (
                    re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", a)
                    and re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", b)
                ):
                    continue
                if a.startswith(b) or b.startswith(a):
                    continue
            elif left.predicate in {"age", "age_previous"}:
                x, y = a.split(), b.split()
                units = {"год": "лет", "года": "лет", "годов": "лет"}
                if units.get(x[-1], x[-1]) != units.get(y[-1], y[-1]) or x[0] == y[0]:
                    continue
            elif a == b:
                continue
            if right.id not in left.contradicts_ids:
                left.contradicts_ids.append(right.id)
            if left.id not in right.contradicts_ids:
                right.contradicts_ids.append(left.id)
