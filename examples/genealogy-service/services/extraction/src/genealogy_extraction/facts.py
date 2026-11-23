"""Explicit historical event adapters over Natasha and dateparser, not a general NLP parser."""

import calendar
import re
from bisect import bisect_left
from datetime import datetime

from dateparser import DateDataParser
from natasha import LOC, Doc
from natasha.extractors import DatesExtractor
from razdel import sentenize

from genealogy_extraction.core import FactAssertion, SourceRef, Span, Uncertain, identifier

MONTH = r"(?:январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|июл[ьяе]|август[ае]?|сентябр[ьяе]|октябр[ьяе]|ноябр[ьяе]|декабр[ьяе])"
YEAR = r"(?:[0-9?]{4}|\?)"
ATOM = rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[./]\d{{1,2}}[./][0-9?]{{2,4}}|(?:[0-9?/]{{1,5}}\s+)?{MONTH}(?:\s+{YEAR})?|{YEAR})"
DATE = re.compile(
    rf"(?<![\w?])(?:(?:около|ок\.|приблизительно|не ранее|не позднее)\s+)?(?:между\s+{ATOM}\s+и\s+{ATOM}|с\s+{ATOM}\s+по\s+{ATOM}|{ATOM}(?:\s*[–—-]\s*{ATOM})?)(?:\s*г(?:ода|оду|одами|\.)?)?(?![\w?])",
    re.I,
)
EVENT = re.compile(
    r"\b(?P<birth>родилс[яѧ]|родилась|рожден[а]?|дата рождения|место рождения|уроженец|уроженка)\b|"
    r"\b(?P<death>умер(?:ла)?|скончал(?:ся|ась)|дата смерти|место смерти)\b|"
    r"\b(?P<marriage>женился|вышла замуж|вступил[аи]? в брак|венчал(?:ся|ась|ись)|поженились|брак заключен|дата брака|место брака)\b|"
    r"\b(?P<residence>жил[аи]?|проживал[аи]?|место жительства|проживание)\b",
    re.I,
)
OTHER_SUBJECT = re.compile(r"\b(?:отец|отца|мать|матери|сын|дочь|жена|жены|муж|супруг\w*)\b", re.I)
UNKNOWN = re.compile(
    r"^(?:неизвест\w*|не\s+(?:указан\w*|установлен\w*)|неразборчиво|[?—-]+)$", re.I
)
AGE = re.compile(
    r"(?<![\w\d])(?:возраст\s*:\s*)?((?:около\s+|ок\.\s+)?\d{1,3}(?:\s*[–—-]\s*\d{1,3})?\s+(?:лет|года?|месяц(?:а|ев)?))(?!\w)",
    re.I,
)
LABELS = re.compile(
    r"\b(?P<label>пол|возраст|сословие|социальное положение|занятие|профессия)\s*:\s*(?P<value>[^;,.\n]{1,120})",
    re.I,
)
SEX = re.compile(r"\b(?P<value>мужского пола|женского пола)\b", re.I)
ROLE = re.compile(
    r"\b(?:крестьян(?:ин|ина|ка|ки)|мещан(?:ин|ина|ка|ки)|купец|купца|дворян(?:ин|ина|ка|ки)|священник(?:а)?|учитель(?:ница|ницы|я)?)\b",
    re.I,
)


def uncertain(raw, *, approximate=False):
    return Uncertain(
        value=None if UNKNOWN.fullmatch(raw.strip()) else raw,
        precision="unknown"
        if UNKNOWN.fullmatch(raw.strip())
        else "approximate"
        if approximate
        else "exact",
        original=raw,
    )


class FactExtractor:
    def __init__(self, morph, segmenter, ner, shadow):
        self.dates = DatesExtractor(morph)
        self.morph = morph
        self.segmenter, self.ner, self.shadow = segmenter, ner, shadow
        self.parser = DateDataParser(
            languages=["ru"],
            settings={
                "STRICT_PARSING": True,
                "REQUIRE_PARTS": ["day", "month", "year"],
                "DATE_ORDER": "DMY",
                "STRICT_DATE_ORDER": "all",
                "PREFER_LOCALE_DATE_ORDER": False,
                "PARSERS": ["absolute-time"],
                "RELATIVE_BASE": datetime(2000, 1, 1),
                "TIMEZONE": "UTC",
                "RETURN_AS_TIMEZONE_AWARE": False,
            },
        )

    def date_value(self, raw, context=""):
        text = self.shadow(raw)[0].lower().strip()
        original = raw
        approx = bool(re.match(r"(?:около|ок\.|приблизительно)\s", text))
        if re.match(r"не (?:ранее|позднее)", text) or "?" in text:
            return Uncertain(value=None, precision="unknown", original=original)
        text = re.sub(r"^(?:около|ок\.|приблизительно)\s+", "", text)
        text = re.sub(r"\s*г(?:ода|оду|одами|\.)?$", "", text)
        pair = re.fullmatch(
            rf"(?:между\s+({ATOM})\s+и\s+({ATOM})|с\s+({ATOM})\s+по\s+({ATOM})|({ATOM})\s*[–—-]\s*({ATOM}))",
            text,
            re.I,
        )
        if pair:
            a, b = [v for v in pair.groups() if v is not None]
            left, right = self.date_value(a, context), self.date_value(b, context)
            if (
                left.value
                and right.value
                and re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", left.value)
                and re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", right.value)
                and left.value <= right.value
            ):
                return Uncertain(
                    value=None,
                    precision="range",
                    earliest=left.value,
                    latest=right.value,
                    original=original,
                )
            return Uncertain(value=None, precision="unknown", original=original)
        precision = "approximate" if approx else "exact"
        if re.fullmatch(MONTH, text, re.I):
            return Uncertain(value=text, precision=precision, original=original)
        if re.fullmatch(r"\d{4}", text) and int(text) > 0:
            return Uncertain(value=text, precision=precision, original=original)
        # Natasha supplies explicitly present components, never the current day/year.
        matches = list(self.dates(text))
        parts = (
            matches[0].fact
            if len(matches) == 1 and matches[0].start == 0 and matches[0].stop == len(text)
            else None
        )
        complete = re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) or (
            parts and all((parts.year, parts.month, parts.day)) and re.search(r"\d{4}", text)
        )
        if complete:
            parsed = self.parser.get_date_data(text).date_obj
            if parsed:
                return Uncertain(
                    value=parsed.strftime("%Y-%m-%d"), precision=precision, original=original
                )
            if parts and re.search(r"старому стилю|ст\.\s*ст\.", context, re.I):
                # Gregorian dateparser cannot validate a Julian leap day. Do not convert it.
                maximum = calendar.monthrange(2000 if parts.year % 4 == 0 else 2001, parts.month)[1]
                if 1 <= parts.day <= maximum:
                    return Uncertain(
                        value=f"{parts.year:04}-{parts.month:02}-{parts.day:02}",
                        precision=precision,
                        original=original,
                    )
        elif parts and not re.search(r"\d{1,2}[./]\d{1,2}[./]\d{2}\b", text):
            if parts.year and parts.month and not parts.day:
                return Uncertain(
                    value=f"{parts.year:04}-{parts.month:02}",
                    precision=precision,
                    original=original,
                )
            if not parts.year and parts.month:
                return Uncertain(value=text, precision=precision, original=original)
        return Uncertain(value=None, precision="unknown", original=original)

    def extract(self, request, mentions, mention_spans):
        text, offsets = self.shadow(request.text)

        # Geometry and every published quote still refer to the original text.
        def original_span(start, end):
            return offsets[start][0], offsets[end - 1][1]

        positions = {s.entity_id: s for s in mention_spans}
        starts, ends = [p[0] for p in offsets], [p[1] for p in offsets]
        mapped = {
            m.id: (
                bisect_left(starts, positions[m.id].start),
                bisect_left(ends, positions[m.id].end) + 1,
            )
            for m in mentions
        }
        facts, spans = [], []

        def emit(mid, predicate, start, end, value, basis, event_id=None):
            if start >= end:
                return None
            a, b = original_span(start, end)
            fid = identifier(request, predicate + "." + mid, a, b)
            if any(f.id == fid for f in facts):
                return fid
            facts.append(
                FactAssertion(
                    id=fid,
                    subject_id=mid,
                    predicate=predicate,
                    value=value,
                    source_refs=[
                        SourceRef(
                            source_id=request.source_id,
                            document_id=request.document_id,
                            page_id=request.page_id,
                            quote=request.text[a:b],
                        )
                    ],
                    confidence=0.55,
                    basis=basis
                    + "; explicit source scope, uncalibrated; no inferred dates or identity",
                    depends_on_ids=[
                        mid,
                        request.input_version_id,
                        *([event_id] if event_id else []),
                    ],
                )
            )
            spans.append(Span(entity_id=fid, start=a, end=b))
            return fid

        def raw(a, b):
            x, y = original_span(a, b)
            return request.text[x:y]

        cursor = 0
        for line in text.splitlines(keepends=True):
            for sentence in sentenize(line):
                sentence_start = cursor + sentence.start
                doc = Doc(sentence.text)
                doc.segment(self.segmenter)
                doc.tag_ner(self.ner)
                locs = [
                    (sentence_start + s.start, sentence_start + s.stop)
                    for s in doc.spans
                    if s.type == LOC
                ]
                owner = None
                for clause in re.finditer(r"[^;]+", sentence.text):
                    cs, ce = sentence_start + clause.start(), sentence_start + clause.end()
                    people = [m for m in mentions if cs <= mapped[m.id][0] < ce]
                    # Translate existing mention spans by binary search, not by reparsing names.
                    people.sort(key=lambda m: positions[m.id].start)
                    shared_marriage = None
                    if len(people) == 2:
                        between = text[mapped[people[0].id][1] : mapped[people[1].id][0]]
                        after = text[mapped[people[1].id][1] : ce]
                        if re.fullmatch(
                            r"\s*(?:женился на|вышла замуж за|вступил[аи]? в брак с)\s*",
                            between,
                            re.I,
                        ):
                            shared_marriage = mapped[people[0].id][1]
                        elif re.fullmatch(r"\s*(?:и|,)\s*", between, re.I) and re.match(
                            r"\s*(?:венчались|поженились|вступили в брак)\b", after, re.I
                        ):
                            shared_marriage = mapped[people[1].id][1]
                    groups = []
                    for i, mention in enumerate(people):
                        ms, me = mapped[mention.id]
                        stop = mapped[people[i + 1].id][0] if i + 1 < len(people) else ce
                        prefix_start = cs if i == 0 else mapped[people[i - 1].id][1]
                        prefix = text[prefix_start:ms]
                        # A coordinated subject is ambiguous: do not assign a shared fact to the last name.
                        coordinated = i > 0 and re.fullmatch(
                            r"\s*(?:,\s*(?:(?:и|или)\s*)?|(?:и|или)\s*)", text[groups[-1][2] : ms]
                        )
                        start = me
                        if (
                            prefix
                            and EVENT.search(prefix)
                            and re.fullmatch(
                                r"\s*(?:родилс[яѧ]|родилась|умер|умерла|скончался|скончалась)\s+(?:(?:сын|дочь|младенец|младеница)\s+)?",
                                prefix,
                                re.I,
                            )
                        ):
                            start = prefix_start
                        oblique_role = (
                            i > 0
                            and OTHER_SUBJECT.search(prefix)
                            and any(
                                p.is_known
                                and "Name" in p.tag
                                and "sing" in p.tag
                                and p.tag.case in {"gent", "datv", "accs", "ablt", "loct"}
                                for word in re.findall(r"[А-Яа-яЁё]+", text[ms:me])
                                for p in self.morph.parse(word)
                            )
                        )
                        groups.append(
                            (mention.id, start, me, stop, bool(coordinated or oblique_role))
                        )
                        for role in ROLE.finditer(prefix):
                            value = raw(prefix_start + role.start(), prefix_start + role.end())
                            predicate = (
                                "occupation"
                                if re.match(r"священник|учител", role.group(), re.I)
                                else "social_status"
                            )
                            emit(
                                mention.id,
                                predicate,
                                prefix_start + role.start(),
                                me,
                                uncertain(value),
                                "Explicit role before this mention",
                            )
                    if people:
                        owner = people[-1].id if not groups[-1][4] else None
                    elif owner:
                        groups = [(owner, cs, cs, ce, False)]
                    for mid, start, me, stop, coordinated in groups:
                        if coordinated and shared_marriage is None:
                            continue
                        boundary = OTHER_SUBJECT.search(text, me, stop)
                        if boundary:
                            stop = boundary.start()
                            for introduction in EVENT.finditer(text, me, stop):
                                if not text[introduction.end() : stop].strip():
                                    stop = introduction.start()
                                    break
                        body = "" if coordinated else text[start:stop]
                        for labelled in LABELS.finditer(body):
                            va, vb = start + labelled.start("value"), start + labelled.end("value")
                            value = raw(va, vb).strip()
                            label = labelled["label"].lower()
                            predicate = {
                                "пол": "sex",
                                "возраст": "age",
                                "сословие": "social_status",
                                "социальное положение": "social_status",
                            }.get(label, "occupation")
                            # A new explicit label/event ends the value; never absorb another person's biography.
                            cut = re.search(
                                r"\s+(?:пол|возраст|сословие|занятие|профессия)\s*:|\s+(?:родился|умер|проживал)\b",
                                value,
                                re.I,
                            )
                            if cut:
                                vb = va + cut.start()
                                value = raw(va, vb).strip()
                            if predicate == "age" and AGE.search(value):
                                continue
                            if re.match(r"не\s", value, re.I) and not UNKNOWN.fullmatch(value):
                                continue
                            if predicate == "sex" and not (
                                UNKNOWN.fullmatch(value)
                                or re.fullmatch(r"мужской|женский|муж|жен", value, re.I)
                            ):
                                continue
                            emit(
                                mid,
                                predicate,
                                start + labelled.start(),
                                vb,
                                uncertain(value),
                                "Explicit labelled " + predicate,
                            )
                        for age in AGE.finditer(body):
                            age_prefix = body[: age.start()].strip(" :,—-()")
                            if (
                                not age.group().lower().startswith("возраст")
                                and age_prefix
                                and not re.search(
                                    r"\b(?:ему|ей|возраст|в возрасте|от роду|умер|умерла)\s*$",
                                    age_prefix,
                                    re.I,
                                )
                            ):
                                continue
                            va, vb = start + age.start(1), start + age.end(1)
                            value = raw(va, vb)
                            bounds = re.search(r"(\d+)\s*[–—-]\s*(\d+)\s+(\w+)", age[1])
                            age_value = uncertain(
                                value, approximate=bool(re.match(r"около|ок\.", age[1], re.I))
                            )
                            if bounds:
                                age_value = (
                                    Uncertain(
                                        value=None,
                                        precision="range",
                                        earliest=bounds[1] + " " + bounds[3],
                                        latest=bounds[2] + " " + bounds[3],
                                        original=value,
                                    )
                                    if int(bounds[1]) <= int(bounds[2])
                                    else Uncertain(value=None, precision="unknown", original=value)
                                )
                            emit(
                                mid,
                                "age",
                                start + age.start(),
                                vb,
                                age_value,
                                "Explicit age; never converted to birth year",
                            )
                        for sex in SEX.finditer(body):
                            sex_original = raw(start + sex.start(), start + sex.end())
                            emit(
                                mid,
                                "sex",
                                start + sex.start(),
                                start + sex.end(),
                                Uncertain(
                                    value="мужской"
                                    if sex.group().lower().startswith("муж")
                                    else "женский",
                                    precision="exact",
                                    original=sex_original,
                                ),
                                "Explicit sex wording",
                            )
                        event_start = start if shared_marriage is None else shared_marriage
                        event_stop = stop if shared_marriage is None else ce
                        events = list(EVENT.finditer(text[event_start:event_stop]))
                        for i, event in enumerate(events):
                            ea, ee = event_start + event.start(), event_start + event.end()
                            end = (
                                event_start + events[i + 1].start()
                                if i + 1 < len(events)
                                else event_stop
                            )
                            tail = text[ee:end]
                            if re.search(r"\bне\s*$", text[max(start, ea - 10) : ea], re.I):
                                continue
                            kind = event.lastgroup
                            if shared_marriage is not None and kind != "marriage":
                                continue
                            # An oblique name in a nested phrase is not automatically the verb's subject.
                            owner_name = text[mapped[mid][0] : mapped[mid][1]]
                            name_cases = [
                                p.tag.case
                                for word in re.findall(r"[А-Яа-яЁё]+", owner_name)
                                for p in self.morph.parse(word)
                                if p.is_known and "Name" in p.tag and "sing" in p.tag
                            ]
                            if shared_marriage is None and (
                                name_cases
                                and "nomn" not in name_cases
                                and not re.match(r"дата|место|урожен", event.group(), re.I)
                            ):
                                continue
                            event_id = emit(
                                mid,
                                kind + "_event",
                                ea,
                                ee,
                                uncertain(raw(ea, ee)),
                                "Explicit event=" + kind,
                            )
                            if "место" not in event.group().lower():
                                unresolved = re.match(
                                    r"\s*[:—-]?\s*(неизвестн[ао]?|не указана|не установлена|неразборчиво|\?|в прошлом году|в этом году|вчера)(?!\w)",
                                    tail,
                                    re.I,
                                )
                                if unresolved:
                                    da, db = ee + unresolved.start(1), ee + unresolved.end(1)
                                    emit(
                                        mid,
                                        kind + "_date",
                                        ea,
                                        db,
                                        Uncertain(
                                            value=None, precision="unknown", original=raw(da, db)
                                        ),
                                        "Explicit unknown or unanchored event date; no current date used",
                                        event_id,
                                    )
                                for date in DATE.finditer(tail):
                                    if re.search(r"\bне\s*$", tail[: date.start()], re.I):
                                        continue
                                    da, db = ee + date.start(), ee + date.end()
                                    value = self.date_value(raw(da, db), text[ea:end])
                                    style = (
                                        "julian"
                                        if re.search(
                                            r"старому стилю|ст\.\s*ст\.", text[ea:end], re.I
                                        )
                                        else "gregorian"
                                        if "новому стилю" in text[ea:end].lower()
                                        else "unknown"
                                    )
                                    emit(
                                        mid,
                                        kind + "_date",
                                        ea,
                                        db,
                                        value,
                                        "Explicit event="
                                        + kind
                                        + "; source calendar="
                                        + style
                                        + "; no missing components filled",
                                        event_id,
                                    )
                            predicate = "residence" if kind == "residence" else kind + "_place"
                            if "место" in event.group().lower():
                                place = re.match(r"\s*[:—-]?\s*([^,;.\n]{1,120})", tail)
                                if place and place[1].strip():
                                    pa, pb = ee + place.start(1), ee + place.end(1)
                                    if re.match(r"не\s", place[1], re.I) and not UNKNOWN.fullmatch(
                                        place[1].strip()
                                    ):
                                        continue
                                    emit(
                                        mid,
                                        predicate,
                                        ea,
                                        pb,
                                        uncertain(raw(pa, pb).strip()),
                                        "Explicit labelled event location=" + kind,
                                        event_id,
                                    )
                            else:
                                for la, lb in locs:
                                    if re.search(r"\bне\s+(?:в|во|из)\s*$", text[ee:la], re.I):
                                        continue
                                    if ee <= la < lb <= end and (
                                        re.search(
                                            r"\b(?:в|во|из|городе|селе|деревне|губернии)\s*$",
                                            text[ee:la],
                                            re.I,
                                        )
                                        or (
                                            not text[ee:la].strip(" :")
                                            and re.match(r"урожен|прожив", event.group(), re.I)
                                        )
                                    ):
                                        if not any(
                                            positions[m.id].start < original_span(la, lb)[1]
                                            and original_span(la, lb)[0] < positions[m.id].end
                                            for m in mentions
                                        ):
                                            emit(
                                                mid,
                                                predicate,
                                                ea,
                                                lb,
                                                uncertain(raw(la, lb)),
                                                "Natasha LOC in explicit event="
                                                + kind
                                                + "; historical place spelling retained",
                                                event_id,
                                            )
            cursor += len(line)
        # Different date granularities can be compatible; never discard an alternative.
        for fact in facts:
            if (
                fact.predicate not in {"birth_date", "death_date"}
                or fact.value.precision != "exact"
                or not re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", fact.value.value or "")
            ):
                continue
            for other in facts:
                if (
                    other.id != fact.id
                    and other.subject_id == fact.subject_id
                    and other.predicate == fact.predicate
                    and other.value.precision == "exact"
                    and re.fullmatch(r"\d{4}(?:-\d{2}){0,2}", other.value.value or "")
                ):
                    style_a = re.search(r"source calendar=(\w+)", fact.basis)
                    style_b = re.search(r"source calendar=(\w+)", other.basis)
                    if style_a and style_b and style_a[1] != style_b[1]:
                        continue
                    common = min(len(fact.value.value), len(other.value.value))
                    if fact.value.value[:common] != other.value.value[:common]:
                        fact.contradicts_ids.append(other.id)
        return facts, spans
