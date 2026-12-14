"""Selective, advisory review using the existing source verifier and extraction DTOs."""

import re
from collections import defaultdict

from genealogy_extraction.core import (
    NAME,
    PAT,
    RecordEvidence,
    RecordReview,
    ReviewCitation,
    ReviewFinding,
)
from genealogy_extraction.evidence_values import NAME_TOKEN, source_view, temporal_evidence
from genealogy_extraction.qwen_evidence import (
    ATTRIBUTES,
    DATE_CUES,
    LINK,
    NAME_FIELDS,
    ROLE_LABEL,
    RecordProof,
    link_conflicting_values,
    source_ref,
)
from genealogy_extraction.segmentation import CAPITAL_NAME, RecordUnit
from genealogy_extraction.source_text import aligned_fragments

REVIEW_PROMPT = """
Дополнительная независимая проверка выбранного фрагмента. Заново проверьте, какие люди
действительно упомянуты: учреждения, заголовки и географические названия не люди.
Проверьте фамилии, имена, отчества, даты, места, события и направление родственных связей.
Ищите пропущенных людей и сведения, даже если исходное извлечение было пустым.
Верните подтверждаемые mentions и facts в прежней схеме; сомнительное опустите.
Историческое написание, инициалы, приблизительные даты и ошибки OCR не разрешают
восстанавливать отсутствующие буквы, компоненты имени или даты. Не исправляйте сам источник.
Сохраните противоречащие показания отдельно. Не разрешайте противоречие выбором одного факта.
Не выводите родство из ФИО, возраста, соседства, роли свидетеля или совместного проживания.
Каждый результат требует дословной цитаты и проверки принадлежности участнику и событию.
Заголовки — только контекст; не извлекайте людей и факты из одних заголовков.
""".strip()

MESSAGES = {
    "rejected_evidence": "Часть первичного ответа не прошла проверку доказательств.",
    "low_confidence": "Низкая оценка уверенности; она не является вероятностью правильности.",
    "ocr_uncertain": "OCR-фрагмент содержит повреждения или помечен для проверки.",
    "suspicious_person": "Упоминание не имеет достаточного персонального контекста.",
    "inconsistent_name_component": "Компонент ФИО не согласуется с исходным полным именем.",
    "incomplete_name": "Неполное или повреждённое имя требует проверки без восстановления букв.",
    "missing_person": "В тексте есть признаки пропущенного упоминания человека.",
    "missing_information": "Явное поле или событие могло быть пропущено.",
    "conflicting_values": "У одного упоминания есть несовместимые значения одного поля.",
    "chronology_conflict": "Даты событий или родства требуют проверки хронологии.",
    "relationship_conflict": "Направления или виды связей требуют проверки.",
    "source_uncertainty": "Структура выбранной записи содержит неопределённость.",
}
PERSON_AFTER_ROLE = re.compile(r"[\s:—–,\-]*(?:" + CAPITAL_NAME + r"|[А-ЯЁѢІѲѴ]\.)")
# Only a trigger to spend a bounded review call, never relationship evidence.
PROSE_RELATION_CUE = re.compile(
    r"\b(?:отец|отцом|мать|матерью|родитель|родителем|родился|родилась|"
    r"поженились|вступил[аи]? в брак|женат|замужем|урожд(?:енная)?|"
    r"девичья фамилия|в девичестве|в замужестве|сменил[а]? фамилию)\b"
)


def has_prose_relation_hint(text, view):
    return bool(PROSE_RELATION_CUE.search(view) and len(re.findall(CAPITAL_NAME, text)) >= 4)


# Missing events are checked in their own sentence. A spouse in one sentence
# cannot fill the slot for a different pair in the next one.
PROSE_EVENTS = (
    (re.compile(r"\b(?:поженились|вступили в брак|женат на|замужем за)\b"), {"spouse"}),
    (
        re.compile(r"\b(?:отец|отцом|мать|матерью|родитель|родил(?:ся|ась) у)\b"),
        {"parent", "child", "father", "mother"},
    ),
    (re.compile(r"\b(?:урожд(?:енная)?|в девичестве|девичья фамилия)\b"), {"maiden_surname"}),
    (re.compile(r"\b(?:приняла фамилию|в замужестве|сменила фамилию)\b"), {"married_surname"}),
)


DAMAGE = re.compile(r"�|\?{1,}|[А-Яа-яЁёѢѣІіѲѳѴѵ][0-9][А-Яа-яЁёѢѣІіѲѳѴѵ]")
ISO = re.compile(r"\d{4}(?:-\d{2}){0,2}")
# Keep both source and response bounded before invoking the client's exact token preflight.
MAX_REVIEW_CHARS = 10000


def citation(request, start, end):
    return ReviewCitation(
        start=start, end=end, source_ref=source_ref(request, request.text[start:end])
    )


def _fact_signature(fact):
    value = fact.value
    return (
        fact.subject_id,
        fact.predicate,
        value.value,
        value.precision,
        value.earliest,
        value.latest,
        value.original,
        tuple(fact.depends_on_ids),
    )


def _date_bounds(fact):
    value = fact.value
    if value.precision != "exact" or not value.value or not ISO.fullmatch(value.value):
        return None
    parts = tuple(map(int, value.value.split("-")))
    return (parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1), (
        parts[0],
        parts[1] if len(parts) > 1 else 12,
        parts[2] if len(parts) > 2 else 31,
    )


def select_review(request, unit, projection):
    """Return source-cited reasons, not a blanket flag for all proposed artifacts."""
    findings = []
    seen = set()
    mentions = {mid: item for mid, (item, _) in projection.mentions.items()}
    spans = {mid: span for mid, (_, span) in projection.mentions.items()}
    facts = [fact for fact, _ in projection.facts.values()]
    checked = [fact.model_copy(deep=True) for fact in facts]
    link_conflicting_values(checked)
    conflicting_ids = {fact.id for fact in checked if fact.contradicts_ids}
    fact_spans = {fact.id: span for fact, span in projection.facts.values()}
    proof = RecordProof(request, unit, spans)

    def add(code, start, end, ids=(), *, missing=False):
        key = code, tuple(ids), start, end
        if key in seen:
            return
        seen.add(key)
        findings.append(
            ReviewFinding(
                code=code,
                assessment="missing" if missing else "doubtful",
                entity_ids=list(ids),
                message=MESSAGES[code],
                citations=[citation(request, start, end)],
            )
        )

    if projection.issues:
        add("rejected_evidence", *unit.ranges[0])
    for field in proof.fields:
        members = [s for s in spans.values() if field.start <= s.start < s.end <= field.end]
        candidates = list(NAME.finditer(field.text))
        role = ROLE_LABEL.match(field.shadow)
        role_name = False
        uncovered_role_name = False
        if role:
            # Shadow offsets differ for final ъ. Locate the tail in the original text.
            _, tail_start = field.absolute(*role.span())
            role_name = bool(PERSON_AFTER_ROLE.match(request.text[tail_start : field.end]))
            masked = list(field.text)
            for span in members:
                masked[span.start - field.start : span.end - field.start] = " " * (
                    span.end - span.start
                )
            tail = "".join(masked)[tail_start - field.start :]
            uncovered_role_name = bool(
                PERSON_AFTER_ROLE.match(tail)
                or re.search(CAPITAL_NAME + r"[ \t]+" + CAPITAL_NAME, tail)
                or re.search(r"\bи\s+" + CAPITAL_NAME, tail)
            )
        event_name = any(
            PERSON_AFTER_ROLE.match(request.text[field.absolute(*cue.span())[1] : field.end])
            for cue in DATE_CUES.finditer(field.shadow)
        )
        if (
            any(
                not any(
                    s.start <= field.start + m.start() and field.start + m.end() <= s.end
                    for s in members
                )
                for m in candidates
            )
            or uncovered_role_name
            or (
                (role_name or event_name or has_prose_relation_hint(field.text, field.shadow))
                and not members
            )
        ):
            add("missing_person", field.start, field.end, missing=True)
        relevant = bool(
            members
            or candidates
            or role_name
            or mentions
            and (
                DATE_CUES.search(field.shadow)
                or any(
                    re.search(r"\b(?:" + pattern + r")\b", field.shadow)
                    for predicate, pattern in ATTRIBUTES.items()
                    if predicate not in {"archive_reference", "source_reference"}
                )
            )
        )
        if not relevant:
            continue
        if unit.part is None and members:
            for marker, predicates in PROSE_EVENTS:
                if marker.search(field.shadow) and not any(
                    f.predicate in predicates
                    and f.subject_id in {s.entity_id for s in members}
                    and fact_spans[f.id].start < field.end
                    and field.start < fact_spans[f.id].end
                    for f in facts
                ):
                    add("missing_information", field.start, field.end, missing=True)
        if DAMAGE.search(field.text):
            add("ocr_uncertain", field.start, field.end, [s.entity_id for s in members])
        for mid in (s.entity_id for s in members):
            mention = mentions[mid]
            if mention.confidence < 0.4:
                add("low_confidence", field.start, field.end, [mid])
            if mention.name.precision == "unknown" or re.search(
                r"[А-ЯЁѢІѲѴ]\.", mention.original_text
            ):
                add("incomplete_name", field.start, field.end, [mid])
            if (
                not NAME.fullmatch(mention.original_text)
                and not proof.roles[mid]
                and not DATE_CUES.search(field.shadow)
                and not any(f.subject_id == mid for f in facts)
                and not (
                    unit.part is None
                    and re.fullmatch(
                        CAPITAL_NAME + r"(?:[ \t]+" + CAPITAL_NAME + r"){1,2}",
                        mention.original_text,
                    )
                    and any(
                        f.predicate in {"father", "mother", "parent", "child", "spouse"}
                        and mid in f.depends_on_ids
                        and f.subject_id != mid
                        for f in facts
                    )
                )
            ):
                add("suspicious_person", field.start, field.end, [mid])
        # A supported approximate or partial date is complete as written, not a reason by itself.
        for cue in DATE_CUES.finditer(field.shadow):
            if not list(temporal_evidence(field.text)):
                continue
            predicate = cue.lastgroup
            if not any(
                f.predicate == predicate
                and fact_spans[f.id].start < field.end
                and field.start < fact_spans[f.id].end
                for f in facts
            ):
                add("missing_information", field.start, field.end, missing=True)
        if any(
            value.precision != "unknown" or "возраст" in field.shadow
            for _, _, value in temporal_evidence(field.text, age=True)
        ) and not any(
            f.predicate in {"age", "age_previous"}
            and fact_spans[f.id].start < field.end
            and field.start < fact_spans[f.id].end
            for f in facts
        ):
            add("missing_information", field.start, field.end, missing=True)
        for predicate, pattern in ATTRIBUTES.items():
            if predicate in {"archive_reference", "source_reference"}:
                continue
            label = re.search(r"\b(?:" + pattern + r")\b\s*[:—-]?\s*(\S.+)", field.shadow)
            if label and not any(
                f.predicate == predicate
                and fact_spans[f.id].start < field.end
                and field.start < fact_spans[f.id].end
                for f in facts
            ):
                add("missing_information", field.start, field.end, missing=True)
    if len(mentions) >= 2 and not any(f.predicate in LINK for f in facts):
        for field in proof.fields:
            if any(
                re.search(r"\b(?:" + pattern + r")\b", field.shadow) for pattern in LINK.values()
            ):
                add("missing_information", field.start, field.end, missing=True)
    relevant = bool(mentions or any(f.code == "missing_person" for f in findings))
    if relevant:
        for fragment, start, end in aligned_fragments(request):
            if any(start < high and low < end for low, high in unit.ranges) and (
                fragment.review_status
                or fragment.confidence is not None
                and fragment.confidence < 0.6
            ):
                # The aligned OCR block can extend beyond this record. Cite only the intersection.
                for low, high in unit.ranges:
                    if start < high and low < end:
                        add("ocr_uncertain", max(start, low), min(end, high))
        if unit.part and unit.part.issues & {
            "unverified_column_alignment",
            "wrapped_name_reading",
            "conflicting_sex_evidence",
        }:
            add("source_uncertainty", *unit.ranges[0])
    groups = defaultdict(list)
    dates = defaultdict(dict)
    relations = defaultdict(set)
    for fact in facts:
        span = fact_spans[fact.id]
        if fact.confidence < 0.4:
            add("low_confidence", span.start, span.end, [fact.id])
        if fact.id in conflicting_ids:
            add("conflicting_values", span.start, span.end, [fact.id])
        if fact.predicate in NAME_FIELDS and fact.value.precision == "exact":
            groups[fact.subject_id, fact.predicate].append(fact)
            name = mentions[fact.subject_id].original_text
            if NAME.fullmatch(name):
                tokens = [token.group() for token in NAME_TOKEN.finditer(name)]
                if len(tokens) == 3:
                    order = (
                        ("given_name", "patronymic", "surname")
                        if re.fullmatch(PAT, tokens[1])
                        else ("surname", "given_name", "patronymic")
                    )
                    expected = tokens[order.index(fact.predicate)]
                    if source_view(fact.value.value) != source_view(expected):
                        add("inconsistent_name_component", span.start, span.end, [fact.id])
        if bounds := _date_bounds(fact):
            dates[fact.subject_id].setdefault(fact.predicate, []).append((bounds, fact))
        if fact.predicate in {"father", "mother", "parent", "child", "spouse", "sibling"}:
            targets = [
                mid for mid in spans if mid != fact.subject_id and mid in fact.depends_on_ids
            ]
            for target in targets:
                relations[fact.subject_id, target].add(fact.predicate)
    for group in groups.values():
        if len({source_view(f.value.value) for f in group}) > 1:
            for fact in group:
                span = fact_spans[fact.id]
                add("conflicting_values", span.start, span.end, [fact.id])
    for mid, events in dates.items():
        for before, after in (
            ("birth_date", "death_date"),
            ("birth_date", "marriage_date"),
            ("marriage_date", "death_date"),
            ("death_date", "burial_date"),
            ("birth_date", "baptism_date"),
        ):
            for a, _ in events.get(before, []):
                for b, _ in events.get(after, []):
                    if a[0] > b[1]:
                        span = spans[mid]
                        add("chronology_conflict", span.start, span.end, [mid])
    for (mid, target), predicates in relations.items():
        reverse = relations.get((target, mid), set())
        if (
            predicates & {"father", "mother", "parent"}
            and (
                predicates & {"child", "spouse", "sibling"}
                or reverse & {"father", "mother", "parent"}
            )
        ) or {"father", "mother"} <= predicates:
            span = spans[mid]
            add("relationship_conflict", span.start, span.end, [mid, target])
        if predicates & {"father", "mother", "parent"}:
            for child, _ in dates[mid].get("birth_date", []):
                for parent, _ in dates[target].get("birth_date", []):
                    if parent[0] > child[1]:
                        span = spans[mid]
                        add("chronology_conflict", span.start, span.end, [mid, target])
    return findings


def review_fragments(request, unit):
    """Review omissions in safe unassigned lines, never combine ambiguous OCR columns."""
    if not unit.part or not unit.part.issues <= {
        "unassigned_record_text",
        "no_reliable_record_boundary",
    }:
        return
    for start, end in unit.ranges:
        for line in re.finditer(r"[^\r\n]+", request.text[start:end]):
            low, high = start + line.start(), start + line.end()
            text = request.text[low:high]
            view = source_view(text)
            role = ROLE_LABEL.match(view)
            if len(text) <= 1500 and (
                NAME.search(text)
                or role
                or DATE_CUES.search(view)
                or has_prose_relation_hint(text, view)
            ):
                yield RecordUnit([(low, high)])


def review_result(request, unit, first, signals, second=None, *, status=None, issue=None):
    """Compare independently grounded passes; absence is a doubt, never a deletion."""
    context = [RecordEvidence(start=start, end=end) for start, end in unit.ranges]
    if unit.part:
        context.extend(RecordEvidence(start=h.start, end=h.end) for h in unit.part.headers)
    result = RecordReview(
        input_version_id=request.input_version_id,
        status=status or ("partial" if second.issues else "completed"),
        reasons=sorted({item.code for item in signals}),
        context=context,
        findings=[item.model_copy(deep=True) for item in signals],
        issues=[issue] if issue else [],
    )
    if second is None:
        return result
    result.mentions = [m for m, _ in second.mentions.values()]
    result.facts = [f for f, _ in second.facts.values()]
    result.spans = [s for _, s in (*second.mentions.values(), *second.facts.values())]
    result.issues.extend(second.issues)
    original_ids = {item.id for item, _ in (*first.mentions.values(), *first.facts.values())}
    for risk in select_review(request, unit, second):
        # Second-pass concerns reference proposals, not entities in the initial extraction.
        ids = risk.entity_ids
        risk.entity_ids = [eid for eid in ids if eid in original_ids]
        risk.proposal_ids = [eid for eid in ids if eid not in original_ids]
        if risk not in result.findings:
            result.findings.append(risk)
    old = {m.id: (m, span) for m, span in first.mentions.values()}
    new = {m.id: (m, span) for m, span in second.mentions.values()}
    old.update({f.id: (f, span) for f, span in first.facts.values()})
    new.update({f.id: (f, span) for f, span in second.facts.values()})
    new_signatures = {_fact_signature(f): f.id for f, _ in second.facts.values()}
    covered_new = set()
    for eid, (entity, span) in old.items():
        equivalent = (
            eid
            if eid in new
            else (
                new_signatures.get(_fact_signature(entity))
                if hasattr(entity, "predicate")
                else None
            )
        )
        if equivalent:
            covered_new.add(equivalent)
            result.findings.append(
                ReviewFinding(
                    code="source_supported",
                    assessment="confirmed",
                    entity_ids=[eid],
                    proposal_ids=[equivalent],
                    message="Оба прохода подтверждают сведения по источнику.",
                    citations=[citation(request, span.start, span.end)],
                )
            )
        else:
            alternatives = [
                pid
                for pid, (candidate, _) in new.items()
                if hasattr(entity, "predicate")
                and hasattr(candidate, "predicate")
                and entity.subject_id == candidate.subject_id
                and entity.predicate == candidate.predicate
            ]
            if not hasattr(entity, "predicate"):
                alternatives = [
                    pid
                    for pid, (candidate, proposed_span) in new.items()
                    if not hasattr(candidate, "predicate")
                    and max(span.start, proposed_span.start) < min(span.end, proposed_span.end)
                ]
            covered_new.update(alternatives)
            result.findings.append(
                ReviewFinding(
                    code="review_disagreement",
                    assessment="correction" if alternatives else "doubtful",
                    entity_ids=[eid],
                    proposal_ids=alternatives,
                    message="Reviewer предлагает проверить альтернативу; исходные сведения сохранены."
                    if alternatives
                    else "Reviewer не подтвердил сведения; это не доказывает их ошибочность.",
                    citations=[citation(request, span.start, span.end)]
                    + [
                        citation(request, new[pid][1].start, new[pid][1].end)
                        for pid in alternatives
                    ],
                )
            )
    for eid, (_, span) in new.items():
        if eid not in covered_new:
            result.findings.append(
                ReviewFinding(
                    code="additional_source_information",
                    assessment="missing",
                    proposal_ids=[eid],
                    message="Дополнительные сведения прошли проверку источника; требуется решение исследователя.",
                    citations=[citation(request, span.start, span.end)],
                )
            )
    return result
