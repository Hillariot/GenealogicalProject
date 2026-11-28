"""Interpret existing OCR structure and explicit historical record labels. No column detection."""

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import pairwise

from genealogy_ocr.result import OCRFragment

from genealogy_extraction.core import (
    ExtractionResult,
    FactAssertion,
    HistoricalRecord,
    RecordContinuation,
    RecordEvidence,
    SourceRef,
    Span,
    Uncertain,
    identifier,
)
from genealogy_extraction.source_text import aligned_fragments, historical_shadow, locate
from genealogy_extraction.source_values import DATE, UNKNOWN

MARKER = re.compile(
    r"^\s*(?P<continued>продолжение\s+)?(?P<kind>двора?|семьи|семья|хозяйства?|записи|запись)\s*(?:№|n[oо]?\.?|номер)?\s*(?P<label>\d{1,5}[а-я]?)\b",
    re.I,
)
ROW = re.compile(r"^\s*(\d{1,4})\s*[.):=]\s*")
PRINTED_ROW = re.compile(r"^\s*(\d{1,4})\s*[.):=](?!\d)\s*")
ENTRY_NUMBER = re.compile(r"^\s*№\s*(\d{1,5}[а-я]?)\b[.\s]*", re.I)
EVENT_START = re.compile(
    r"\b(?:(?P<birth>родился|родилась|рожден[ао]?|рождение)"
    r"|(?P<marriage>брак|венчани[ея]|венчаны|обвенчаны|бракосочетались)"
    r"|(?P<death>умер|умерла|скончался|скончалась|смерть))\b",
    re.I,
)
NAME_PREFIX = re.compile(r"[А-ЯЁ][а-яё]+(?:[- ][А-ЯЁ][а-яё]+){0,3}")
ORDINAL_DAY = re.compile(r"^\d{1,2}-го\s+(?=\d{4}\b)", re.I)
PARAGRAPH_BREAK = re.compile(r"\r?\n[ \t]*\r?\n")
AMBIGUOUS_BOUNDARIES = {
    "ambiguous_ocr_layout",
    "multiple_possible_records",
    "unverified_column_alignment",
}
ROLE = re.compile(
    r"(?:(?:его|ее|их)\s+)?(?P<role>глава двора|хозяин|жена|сын|дочь|отец|мать|жених|невеста|родившийся|родившаяся|младенец|младеница|ребенок|умерший|умершая|восприемник|восприемники)(?:\s+(?:его|ее|их|главы двора))?\s*[:—-]?\s*$",
    re.I,
)
ROLES = {
    "глава двора": "head",
    "хозяин": "head",
    "жена": "wife",
    "сын": "son",
    "дочь": "daughter",
    "отец": "father",
    "мать": "mother",
    "жених": "groom",
    "невеста": "bride",
    "родившийся": "child",
    "родившаяся": "child",
    "младенец": "child",
    "младеница": "child",
    "ребенок": "child",
    "умерший": "deceased",
    "умершая": "deceased",
    "восприемник": "godparent",
    "восприемники": "godparent",
}
MALE = {"father", "groom", "son"}
FEMALE = {"wife", "mother", "bride", "daughter"}


@dataclass
class Line:
    start: int
    end: int
    fragment: OCRFragment | None = None
    block: str | None = None
    column: str | None = None
    row: str | None = None


@dataclass
class Part:
    label: str
    kind: str
    marker: Line
    continued: bool
    lines: list[Line] = field(default_factory=list)
    headers: list[Line] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=dict)
    issues: set[str] = field(default_factory=set)


def _section(text):
    marker = MARKER.match(text)
    title = text[marker.end() :] if marker else text
    title = title.strip(" .:;—-")
    for kind, pattern in (
        ("birth", r"рождение|крещение|о родившихся|о крестившихся|родившиеся"),
        ("marriage", r"брак|венчание|о бракосочетавшихся|бракосочетавшиеся"),
        ("death", r"смерть|об умерших|умершие"),
    ):
        if re.fullmatch(pattern, title, re.I):
            return kind
    return None


def _column(text):
    text = text.strip(" .:").lower()
    if re.fullmatch(r"(?:имена\s+)?(?:мужеский|мужской)\s+пол(?:\s+имена)?", text):
        return "male_names"
    if re.fullmatch(r"(?:имена\s+)?женский\s+пол(?:\s+имена)?", text):
        return "female_names"
    words = set(re.findall(r"[а-я]+", text))
    if (
        {"женский", "пол"} <= words
        and words & {"лет", "лета"}
        and words <= {"женский", "пол", "имена", "и", "возраст", "в", "лет", "лета", "годы"}
    ):
        return "female_names_with_age"
    if (
        re.match(
            r"^(?:возраст|лета?|лет|по (?:предыдущ|последн|прошл)|ныне|муж.+пол|жен.+пол)", text
        )
        and re.search(r"возраст|лета?|лет", text)
        and re.search(r"муж|жен", text)
    ):
        sex = "male" if "муж" in text else "female"
        if re.search(r"предыдущ|по последней|прошлой", text):
            return sex + "_age_previous"
        if re.search(r"ныне|текущ|на лицо", text):
            return sex + "_age_current"
        return "unknown_age"
    if text in ROLES:
        return ROLES[text]
    fields = {
        "дата рождения": "birth_date",
        "дата брака": "marriage_date",
        "дата смерти": "death_date",
        "дата крещения": "baptism_date",
        "место рождения": "birth_place",
        "место брака": "marriage_place",
        "место смерти": "death_place",
        "место крещения": "baptism_place",
        "возраст умершего (лет)": "death_age",
    }
    return fields.get(text)


def _lines(request):
    blocks = {f.fragment_id: f for f in request.fragments if f.kind == "block" and f.fragment_id}
    selected = []
    for fragment, start, end in aligned_fragments(request):
        if fragment.kind != "line":
            continue
        duplicates = [line for line in selected if line.start < end and start < line.end]
        if duplicates:
            # Native line identity is preferred to an overlapping layout duplicate.
            if (
                all(line.start == start and line.end == end for line in duplicates)
                and fragment.parent_id in blocks
            ):
                selected = [line for line in selected if line not in duplicates]
            else:
                continue
        selected.append(
            Line(start, end, fragment, fragment.parent_id if fragment.parent_id in blocks else None)
        )
    for match in re.finditer(r"[^\r\n]+", request.text):
        if match.group().strip() and not any(
            line.start < match.end() and match.start() < line.end for line in selected
        ):
            selected.append(Line(match.start(), match.end()))
    return sorted(selected, key=lambda line: line.start)


def _metrical_intro(text):
    value = ORDINAL_DAY.sub("", text.lstrip())
    date = DATE.match(value)
    if date and (event := EVENT_START.match(value[date.end() :].lstrip(" .,:—-"))):
        return event.lastgroup
    event = EVENT_START.search(value)
    if event and NAME_PREFIX.fullmatch(value[: event.start()].strip()):
        if DATE.match(value[event.end() :].lstrip(" .,:—-")):
            return event.lastgroup
    return None


def _bare_marker(request, part, shadow):
    if not part or len(part.lines) != 1:
        return False
    text = shadow(request.text[part.marker.start : part.marker.end])[0]
    marker = MARKER.match(text) or ENTRY_NUMBER.match(text) or PRINTED_ROW.match(text)
    return bool(marker and (not text[marker.end() :].strip(" .:—-") or _section(text)))


def _untrusted(line, *, heading_candidates=False):
    return line.fragment is not None and (
        line.fragment.review_status is not None
        or (heading_candidates and line.fragment.role == "heading_candidate")
    )


def _discover(request, lines, shadow, *, separate=False):
    """Find explicit records in native blocks. Qwen defers cross-column joins."""
    by_block = defaultdict(list)
    for line in lines:
        by_block[line.block].append(line)
    parts = {}
    known_types = defaultdict(set)
    section_kinds = set()
    for line in lines:
        text = shadow(request.text[line.start : line.end])[0]
        marker = MARKER.match(text)
        if not separate and not marker:
            continue
        kind = _section(text)
        if kind and not _untrusted(line, heading_candidates=separate):
            if marker:
                known_types[marker["label"]].add(kind)
            if separate:
                section_kinds.add(kind)
    page_section = next(iter(section_kinds)) if len(section_kinds) == 1 else None
    for block, items in by_block.items():
        current = None
        column = None
        header = None
        section = None
        section_header = None
        occurrences = defaultdict(int)
        for line in items:
            original = request.text[line.start : line.end]
            text = shadow(original)[0]
            marker = MARKER.match(text)
            untrusted = _untrusted(line, heading_candidates=separate)
            role = _column(text)
            if role:
                if untrusted:
                    column, header = None, None
                    if separate:
                        current = None
                    elif current:
                        current.issues.add("untrusted_column_heading")
                else:
                    if separate and column and column != role:
                        current = None
                    column, header = role, line
                continue
            explicit_section = _section(text)
            if (
                explicit_section
                and not (separate and marker)
                and (
                    re.fullmatch(
                        r"\s*(?:рождение|брак|венчание|смерть|крещение|о родившихся|о крестившихся|об умерших|о бракосочетавшихся)\s*[.:]?\s*",
                        text,
                        re.I,
                    )
                    or (line.fragment and line.fragment.role == "heading")
                )
            ):
                if untrusted:
                    section, section_header, current = None, None, None
                    if separate:
                        column, header = None, None
                    continue
                if separate:
                    current, column, header = None, None, None
                section = explicit_section
                section_header = line
                continue
            if marker:
                if untrusted:
                    current = None
                    continue
                label = marker["label"]
                kind = (
                    "household"
                    if marker["kind"].lower().startswith(("двор", "сем", "хозяйств"))
                    else explicit_section
                    or section
                    or (
                        next(iter(known_types[label]))
                        if column and block is not None and len(known_types[label]) == 1
                        else "unknown"
                    )
                )
                continued = bool(marker["continued"])
                if not (continued and current and current.label == label and current.kind == kind):
                    occurrences[(kind, label)] += 1
                    # Matching labels join native columns only with explicit semantic headings.
                    scope = (
                        None if not separate and column and block is not None else block or "text"
                    )
                    key = (kind, label, occurrences[(kind, label)], scope)
                    current = parts.setdefault(key, Part(label, kind, line, continued))
                    if kind == "unknown":
                        current.issues.add("unknown_record_type")
                current.lines.append(line)
                if section_header and section_header not in current.headers:
                    current.headers.append(section_header)
                if separate and header:
                    if header not in current.headers:
                        current.headers.append(header)
                    current.columns[block or f"text:{header.start}"] = column
                    line.column = column
                if continued and current.marker == line:
                    current.issues.add("continuation_without_prior_page")
                continue
            # A printed entry number is used only under an explicit metrical section.
            metrical = request.document_type == "metric_book"
            row = (PRINTED_ROW if separate and metrical else ROW).match(text)
            if metrical:
                number = (ENTRY_NUMBER.match(text) or row) if separate else row
                tail = text[number.end() :] if number else text
                event_kind = _metrical_intro(tail) if separate and not column else None
                row_kind = section or (page_section if separate and block and column else None)
                if separate and number:
                    row_kind = event_kind or _section(tail) or row_kind
                if separate and (number or event_kind) and untrusted:
                    current = None
                    continue
                if row_kind and number:
                    label = number[1]
                    scope = (
                        None if not separate and column and block is not None else block or "text"
                    )
                    if separate:
                        occurrences[(row_kind, label)] += 1
                    key = (
                        row_kind,
                        label,
                        occurrences[(row_kind, label)] if separate else 1,
                        scope,
                    )
                    current = parts.setdefault(key, Part(label, row_kind, line, False))
                elif event_kind:
                    if not _bare_marker(request, current, shadow) or current.kind not in {
                        "unknown",
                        event_kind,
                    }:
                        label = f"line-{line.start}"
                        current = Part(label, event_kind, line, False)
                        parts[(event_kind, label, 1, block)] = current
                    elif current.kind == "unknown":
                        current.kind = event_kind
                        current.issues.discard("unknown_record_type")
            if current is None:
                continue
            if (
                separate
                and metrical
                and current.lines
                and DATE.fullmatch(text.strip(" .,:—-"))
                and PARAGRAPH_BREAK.search(request.text[current.lines[-1].end : line.start])
            ):
                # A standalone date in a new paragraph could begin an entry. Leave it
                # unassigned until another independently supported boundary appears.
                current = None
                continue
            line.column = column
            line.row = row[1] if row else None
            if line.row is None and column and "_age_" in column:
                numbered = re.fullmatch(r"\s*(\d{1,4})\s+(?:\d{1,3}|[?—-])\s*", text)
                line.row = numbered[1] if numbered else None
            current.lines.append(line)
            if section_header and section_header not in current.headers:
                current.headers.append(section_header)
            if header and header not in current.headers:
                current.headers.append(header)
            if column:
                current.columns[block or f"text:{header.start}"] = column
                if column == "unknown_age":
                    current.issues.add("ambiguous_age_column")
            if line.fragment and line.fragment.review_status:
                current.issues.add("ocr_line_" + line.fragment.review_status)
    return sorted(parts.values(), key=lambda part: part.marker.start)


def record_layout(request) -> tuple[list[Line], list[Part]]:
    lines = _lines(request)
    return lines, _discover(request, lines, historical_shadow, separate=True)


def _fold_names(request, parts, extractor):
    chars = list(request.text)
    for part in parts:
        for left, right in pairwise(part.lines):
            if (
                left.block != right.block
                or not request.text[left.end : right.start].isspace()
                or right.row
                or (left.fragment and left.fragment.review_status)
                or (right.fragment and right.fragment.review_status)
            ):
                continue
            a = historical_shadow(request.text[left.start : left.end])[0]
            b = historical_shadow(request.text[right.start : right.end])[0]
            if MARKER.match(b) or _column(b) or ROLE.match(b) or not re.match(r"\s*[А-ЯЁ]", b):
                continue
            row = ROW.match(a)
            name_start = row.end() if row else 0
            labelled = re.match(
                r"\s*(?:ФИО|глава двора|хозяин|родившийся|жених|невеста|умерший)\s*:\s*",
                a[name_start:],
                re.I,
            )
            if labelled:
                name_start += labelled.end()
            elif left.column not in {"father", "mother", "child", "groom", "bride", "deceased"}:
                continue
            if len(re.findall(r"[А-ЯЁ][а-яё]+", a[name_start:])) not in {1, 2}:
                continue
            with extractor.lock:
                matches = list(extractor.names(a[name_start:] + " " + b))
            if not any(
                m.start == 0 and m.fact.first and m.fact.middle and m.fact.last for m in matches
            ):
                continue
            for index in range(left.end, right.start):
                if chars[index] in "\r\n":
                    chars[index] = " "
            part.issues.add("wrapped_name_reading")
    return "".join(chars)


def extract_records(extractor, request):
    lines = _lines(request)
    parts = _discover(request, lines, historical_shadow)
    view = _fold_names(request, parts, extractor)
    analyzed = extractor._extract_plain(request.model_copy(update={"text": view, "fragments": []}))
    data = analyzed.model_dump()
    data.update(
        request=request.model_dump(),
        text_sha256=hashlib.sha256(request.text.encode()).hexdigest(),
        locations=[],
        extractor="historical-records-1.0",
    )
    spans = {s.entity_id: s for s in analyzed.spans}
    for mention in data["mentions"]:
        span = spans[mention["id"]]
        raw = request.text[span.start : span.end]
        mention["original_text"] = raw
        mention["name"].update(value=raw, original=raw)
        for ref in mention["source_refs"]:
            ref["quote"] = raw
    for fact in data["facts"]:
        span = spans[fact["id"]]
        for ref in fact["source_refs"]:
            ref["quote"] = request.text[span.start : span.end]
        original = fact["value"]["original"]
        if original:
            pos = view.find(original, span.start, span.end)
            if pos >= 0:
                fact["value"]["original"] = request.text[pos : pos + len(original)]
    result = ExtractionResult.model_validate(data)
    people = {m.id: m for m in result.mentions}

    def emit(mid, predicate, start, end, value, basis, dependencies=()):
        for fact in result.facts:
            span = spans[fact.id]
            if (
                fact.subject_id == mid
                and fact.predicate == predicate
                and fact.value == value
                and span.start < end
                and start < span.end
            ):
                return fact.id
        fid = identifier(request, predicate + "." + mid, start, end)
        if any(f.id == fid for f in result.facts):
            return fid
        result.facts.append(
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
                        quote=request.text[start:end],
                    )
                ],
                basis=basis + "; explicit historical record, no identity inference",
                confidence=0.5,
                depends_on_ids=list(dict.fromkeys([mid, request.input_version_id, *dependencies])),
            )
        )
        span = Span(entity_id=fid, start=start, end=end)
        result.spans.append(span)
        spans[fid] = span
        return fid

    for part in parts:
        evidence_lines = sorted(
            {(line.start, line.end): line for line in [*part.lines, *part.headers]}.values(),
            key=lambda line: line.start,
        )
        evidence = [
            RecordEvidence(start=line.start, end=line.end, fragment=line.fragment)
            for line in evidence_lines
        ]
        marker = next(
            e for e in evidence if (e.start, e.end) == (part.marker.start, part.marker.end)
        )
        record = HistoricalRecord(
            id=identifier(request, "record." + part.kind, part.marker.start, part.marker.end),
            label=part.label,
            record_type=part.kind,
            marker=marker,
            evidence=evidence,
            source_refs=[
                SourceRef(
                    source_id=request.source_id,
                    document_id=request.document_id,
                    page_id=request.page_id,
                    quote=request.text[e.start : e.end],
                )
                for e in evidence
            ],
            mention_ids=[
                m.id
                for m in result.mentions
                if any(line.start <= spans[m.id].start < line.end for line in part.lines)
            ],
            column_roles=part.columns,
            continued=part.continued,
            issues=sorted(part.issues),
            uncertain=bool(part.issues),
        )
        result.records.append(record)
        membership = {}
        role_ids = {}
        role_sources = {}
        line_people = {}
        for line in part.lines:
            mids = sorted(
                [mid for mid in record.mention_ids if line.start <= spans[mid].start < line.end],
                key=lambda mid: spans[mid].start,
            )
            line_people[(line.start, line.end)] = mids
            for index, mid in enumerate(mids):
                membership[mid] = emit(
                    mid,
                    "household_member" if part.kind == "household" else "record_member",
                    part.marker.start,
                    part.marker.end,
                    Uncertain(
                        value=record.id,
                        precision="exact",
                        original=request.text[part.marker.start : part.marker.end],
                    ),
                    "Source record membership; record_id=" + record.id,
                )
                if line.row:
                    record.row_keys[mid] = line.row
                prefix_start = line.start if index == 0 else spans[mids[index - 1]].end
                prefix = historical_shadow(request.text[prefix_start : spans[mid].start])[0]
                row = ROW.match(prefix)
                if row:
                    prefix = prefix[row.end() :]
                prefix = prefix.strip(" ,;")
                matched = ROLE.fullmatch(prefix)
                role = (
                    ROLES[matched["role"].lower()]
                    if matched
                    else line.column
                    if line.column in set(ROLES.values()) and len(mids) == 1
                    else None
                )
                if (
                    role in {"father", "mother", "wife", "son", "daughter"}
                    and matched
                    and ":" not in prefix
                    and not re.search(r"\b(?:его|ее|их)\b", prefix, re.I)
                ):
                    role = None
                    record.issues.append("ambiguous_relation_wording")
                if line.fragment and line.fragment.review_status:
                    role = None
                if role:
                    record.roles[mid] = role
                    role_sources[mid] = line
                    role_evidence = (
                        next(
                            (
                                h
                                for h in part.headers
                                if h.block == line.block
                                and _column(historical_shadow(request.text[h.start : h.end])[0])
                                == line.column
                            ),
                            line,
                        )
                        if not matched
                        else line
                    )
                    original = prefix or request.text[role_evidence.start : role_evidence.end]
                    role_ids[mid] = emit(
                        mid,
                        "record_role",
                        role_evidence.start,
                        role_evidence.end,
                        Uncertain(value=role, precision="exact", original=original),
                        "Explicit participant role; record_id=" + record.id,
                        [membership[mid]],
                    )
                role_sex = "мужской" if role in MALE else "женский" if role in FEMALE else None
                column_sex = (
                    "мужской"
                    if line.column == "male_names"
                    else "женский"
                    if line.column in {"female_names", "female_names_with_age"}
                    else None
                )
                sex_evidence = [(role_sex, role_evidence)] if role_sex else []
                if column_sex and column_sex != role_sex:
                    source = next(
                        (
                            h
                            for h in part.headers
                            if h.block == line.block
                            and _column(historical_shadow(request.text[h.start : h.end])[0])
                            == line.column
                        ),
                        line,
                    )
                    sex_evidence.append((column_sex, source))
                if len(sex_evidence) == 2:
                    record.issues.append("conflicting_sex_evidence")
                for sex, source in sex_evidence:
                    if line.fragment and line.fragment.review_status:
                        continue
                    emit(
                        mid,
                        "sex",
                        source.start,
                        source.end,
                        Uncertain(
                            value=sex,
                            precision="exact",
                            original=request.text[source.start : source.end],
                        ),
                        "Explicit role/sex column; record_id=" + record.id,
                        [membership[mid]],
                    )
                if (
                    line.column == "female_names_with_age"
                    and len(mids) == 1
                    and not (line.fragment and line.fragment.review_status)
                ):
                    suffix = request.text[spans[mid].end : line.end].strip(" ,;.")
                    if re.fullmatch(r"\d{1,3}|[?—-]", suffix) and not any(
                        f.subject_id == mid
                        and f.predicate == "sex"
                        and f.value.value not in {None, "женский"}
                        for f in result.facts
                    ):
                        emit(
                            mid,
                            "age",
                            line.start,
                            line.end,
                            Uncertain(
                                value=suffix + " лет" if suffix.isdigit() else None,
                                precision="exact" if suffix.isdigit() else "unknown",
                                original=suffix,
                            ),
                            "Explicit female names-and-age cell; years in heading; no numeric-column proximity",
                            [membership[mid]],
                        )
                    elif suffix and not re.fullmatch(r"\d{1,3}\s+л[еѣ]т[ъ]?", suffix, re.I):
                        record.issues.append("ambiguous_inline_age")
        _numeric_ages(request, part, record, result, emit, historical_shadow)
        _metric_fields(
            extractor, request, part, record, emit, membership, role_ids, historical_shadow
        )
        _relations(request, record, role_sources, people, spans, emit, role_ids)
        record.issues = sorted(set(record.issues))
        record.uncertain = bool(record.issues)
    result.locations = locate(request, result.spans)
    result.limitations.extend(
        [
            "Only explicit record markers, native block hierarchy and semantic headings are interpreted; no column detection",
            "Numeric ages require a unique explicit row key and a sex/current-or-previous column role; no nearest-number assignment",
            "Cross-page continuation requires an explicit matching marker and adjacent input pages; unresolved pronouns are retained as record roles",
        ]
    )
    return ExtractionResult.model_validate(result.model_dump())


def numeric_age_cell(text, part, line, shadow):
    match = re.fullmatch(
        r"\s*(\d{1,4})(?:\s*[.):=]\s*|\s+)(\d{1,3}|[?—-])\s*",
        shadow(text[line.start : line.end])[0],
    )
    if match:
        for header in part.headers:
            title = shadow(text[header.start : header.end])[0]
            if (
                header.block == line.block
                and _column(title) == line.column
                and re.search(r"\s*лет|лета", title, re.I)
            ):
                return match
    return None


def _numeric_ages(request, part, record, result, emit, shadow):
    bindings = defaultdict(list)
    for line in part.lines:
        if not line.column or "_age_" not in line.column:
            continue
        match = numeric_age_cell(request.text, part, line, shadow)
        if not match:
            record.issues.append("unbound_numeric_age")
            continue
        sex = "мужской" if line.column.startswith("male") else "женский"
        candidates = [
            mid
            for mid in record.mention_ids
            if record.row_keys.get(mid) == match[1]
            and any(
                f.subject_id == mid and f.predicate == "sex" and f.value.value == sex
                for f in result.facts
            )
            and not any(
                f.subject_id == mid and f.predicate == "sex" and f.value.value not in {None, sex}
                for f in result.facts
            )
        ]
        if len(candidates) != 1 or (line.fragment and line.fragment.review_status):
            record.issues.append("ambiguous_age_row")
            continue
        bindings[(candidates[0], line.column)].append((line, match[2]))
    for (mid, column), cells in bindings.items():
        if len(cells) != 1:
            record.issues.append("ambiguous_age_cells")
            continue
        line, number = cells[0]
        predicate = "age_at_previous_revision" if column.endswith("previous") else "age"
        emit(
            mid,
            predicate,
            line.start,
            line.end,
            Uncertain(
                value=number + " лет" if number.isdigit() else None,
                precision="exact" if number.isdigit() else "unknown",
                original=request.text[line.start : line.end],
            ),
            "Explicit row="
            + record.row_keys[mid]
            + "; column="
            + column
            + "; unit=years from source heading; no age-derived date",
        )


def _metric_fields(extractor, request, part, record, emit, membership, role_ids, shadow):
    if part.kind not in {"birth", "marriage", "death"}:
        return
    role = "child" if part.kind == "birth" else "deceased" if part.kind == "death" else None
    targets = (
        [mid for mid in record.mention_ids if record.roles.get(mid) == role]
        if role
        else [mid for mid in record.mention_ids if record.roles.get(mid) in {"groom", "bride"}]
    )
    if (role and len(targets) != 1) or (
        not role
        and (len(targets) != 2 or {record.roles[mid] for mid in targets} != {"groom", "bride"})
    ):
        record.issues.append("unresolved_event_participants")
        return

    def event_for(mid, kind):
        return emit(
            mid,
            kind + "_event",
            part.marker.start,
            part.marker.end,
            Uncertain(
                value=kind,
                precision="exact",
                original=request.text[part.marker.start : part.marker.end],
            ),
            "Explicit metric record event=" + kind,
            [membership[mid], *([role_ids[mid]] if mid in role_ids else [])],
        )

    for mid in targets:
        event_for(mid, part.kind)
    for line in part.lines:
        if line.fragment and line.fragment.review_status:
            continue
        text = shadow(request.text[line.start : line.end])[0]
        field_match = re.match(
            r"\s*(Дата рождения|Дата брака|Дата смерти|Дата крещения|Место рождения|Место брака|Место смерти|Место крещения|Возраст умершего \(лет\))\s*:\s*(.+)",
            text,
            re.I,
        )
        column = _column(field_match[1]) if field_match else line.column
        value_text = field_match[2] if field_match else text
        if column == "death_age" and part.kind == "death":
            number = value_text.strip()
            if re.fullmatch(r"\d{1,3}|[?—-]", number):
                for mid in targets:
                    emit(
                        mid,
                        "age",
                        line.start,
                        line.end,
                        Uncertain(
                            value=number + " лет" if number.isdigit() else None,
                            precision="exact" if number.isdigit() else "unknown",
                            original=number,
                        ),
                        "Explicit deceased age field; unit=years; no age-derived date",
                        [event_for(mid, "death")],
                    )
            else:
                record.issues.append("ambiguous_deceased_age")
            continue
        if not column or not column.endswith(("_date", "_place")):
            continue
        kind = column.rsplit("_", 1)[0]
        if kind != part.kind and not (kind == "baptism" and part.kind == "birth"):
            continue
        if column.endswith("_date"):
            match = DATE.search(value_text)
            if match:
                # A length-changing historical spelling is parsed from the original field, not synthetic OCR.
                original = request.text[line.start : line.end]
                with extractor.lock:
                    value = extractor.facts.date_value(match.group(), text)
                value.original = (
                    original[original.find(":") + 1 :].strip() if field_match else original
                )
            elif UNKNOWN.fullmatch(value_text.strip()):
                value = Uncertain(
                    value=None, precision="unknown", original=request.text[line.start : line.end]
                )
            else:
                continue
        else:
            original = request.text[line.start : line.end]
            value_raw = (
                original[original.find(":") + 1 :].strip() if field_match else original.strip()
            )
            value = Uncertain(
                value=None if UNKNOWN.fullmatch(value_raw) else value_raw,
                precision="unknown" if UNKNOWN.fullmatch(value_raw) else "exact",
                original=value_raw,
            )
        for mid in targets:
            event = event_for(mid, kind)
            emit(
                mid,
                column,
                line.start,
                line.end,
                value,
                "Explicit metric field; participant_role=" + record.roles[mid],
                [event],
            )


def _relations(request, record, role_sources, people, spans, emit, role_ids):
    by_role = defaultdict(list)
    for mid, role in record.roles.items():
        by_role[role].append(mid)
    links = []
    if record.record_type == "household" and len(by_role["head"]) == 1:
        head = by_role["head"][0]
        for mid in record.mention_ids:
            role = record.roles.get(mid)
            if role not in {"wife", "son", "daughter"}:
                continue
            line = role_sources[mid]
            wording = request.text[line.start : spans[mid].start]
            preceding = [
                person for person in record.mention_ids if spans[person].end <= spans[mid].start
            ]
            # A possessive after several people has no safe antecedent. Row/box proximity
            # does not establish that it refers to the head rather than a preceding child.
            if not re.search(r"главы\s+двора", wording, re.I) and preceding != [head]:
                record.issues.append("unresolved_relation_target")
                continue
            if role == "wife":
                links.append((mid, head, "spouse"))
            else:
                links.append((mid, head, "parent"))
    if record.record_type == "birth" and len(by_role["child"]) == 1:
        child = by_role["child"][0]
        for role in ("father", "mother"):
            if len(by_role[role]) == 1:
                links.append((child, by_role[role][0], role))
    for subject, target, predicate in links:
        a = min(
            spans[subject].start,
            spans[target].start,
            role_sources[subject if subject in role_sources else target].start,
        )
        b = max(spans[subject].end, spans[target].end)
        emit(
            subject,
            predicate,
            a,
            b,
            Uncertain(
                value=people[target].name.original, precision="exact", original=request.text[a:b]
            ),
            "Explicit participant wording within unique source record; target mention=" + target,
            [
                target,
                *([role_ids[subject]] if subject in role_ids else []),
                *([role_ids[target]] if target in role_ids else []),
            ],
        )


def link_continuations(results):
    # Adjacent supplied pages only. Same labels alone never merge records or people.
    ordered = sorted(
        results,
        key=lambda result: (
            result.request.document_id,
            result.request.page_number or 0,
            result.request.page_id,
        ),
    )
    previous = None
    for result in ordered:
        request = result.request
        if (
            previous
            and request.page_number
            and previous.request.page_number
            and request.page_number == previous.request.page_number + 1
            and request.document_id == previous.request.document_id
            and request.source_id == previous.request.source_id
            and request.document_type == previous.request.document_type
        ):
            for record in result.records:
                if not record.continued:
                    continue
                if (
                    len(
                        [
                            item
                            for item in result.records
                            if item.label == record.label
                            and (
                                item.record_type == record.record_type
                                or "unknown" in {item.record_type, record.record_type}
                            )
                        ]
                    )
                    != 1
                ):
                    if "ambiguous_continuation_label" not in record.issues:
                        record.issues.append("ambiguous_continuation_label")
                    record.uncertain = True
                    continue
                candidates = [
                    r
                    for r in previous.records
                    if r.label == record.label
                    and (r.record_type == record.record_type or record.record_type == "unknown")
                ]
                if len(candidates) != 1:
                    if len(candidates) > 1 and "ambiguous_continuation_label" not in record.issues:
                        record.issues.append("ambiguous_continuation_label")
                        record.uncertain = True
                    continue
                parent = candidates[0]
                if AMBIGUOUS_BOUNDARIES.intersection((*record.issues, *parent.issues)):
                    if "continuation_boundary_unverified" not in record.issues:
                        record.issues.append("continuation_boundary_unverified")
                    record.uncertain = True
                    continue
                if (record.marker.fragment and record.marker.fragment.review_status) or (
                    parent.marker.fragment and parent.marker.fragment.review_status
                ):
                    continue
                old = record.id
                record.id = parent.id
                record.continuation_of = RecordContinuation(
                    record_id=parent.id,
                    input_version_id=previous.request.input_version_id,
                    source_ref=SourceRef(
                        source_id=request.source_id,
                        document_id=request.document_id,
                        page_id=previous.request.page_id,
                        quote=previous.request.text[parent.marker.start : parent.marker.end],
                    ),
                    start=parent.marker.start,
                    end=parent.marker.end,
                )
                record.issues = [
                    issue
                    for issue in record.issues
                    if issue
                    not in {
                        "continuation_without_prior_page",
                        "ambiguous_continuation_label",
                        "continuation_boundary_unverified",
                    }
                ]
                record.uncertain = bool(record.issues)
                for fact in result.facts:
                    if (
                        fact.predicate in {"household_member", "record_member"}
                        and fact.value.value == old
                    ):
                        fact.value.value = record.id
                        fact.basis = fact.basis.replace(old, record.id)
        previous = result
    return [ExtractionResult.model_validate(result.model_dump()) for result in results]
