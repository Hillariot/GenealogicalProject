"""Deterministic, conservative direct evidence over verified immutable text snapshots."""

import re
from bisect import bisect_left
from collections import Counter, defaultdict
from itertools import chain

from .context import RelationshipContext
from .models import (
    ALGORITHM_VERSION,
    Participant,
    ProvenanceRef,
    RelationshipEvidence,
    RelationshipProposal,
    RelationshipResult,
    RelationshipSpec,
    digest,
)
from .record_context import memberships, same_record, text_units
from .rules import (
    HEAD_ROLE,
    canonical_roles,
    cue_matches,
    describe_role,
    guard_reasons,
    normalize,
    parse,
)

EXPLANATIONS = {
    "negation": "Источник содержит отрицание; положительная связь не предлагается.",
    "reported_claim": "Цитирование или пересказ чужого утверждения требует проверки.",
    "unresolved_pronoun": "Местоименная отсылка не разрешена в конкретное упоминание.",
    "illegible_text": "В тексте есть неразборчивые или утраченные сведения.",
    "non_kin_role": "Опека, восприемничество или свидетельство не доказывают родство.",
    "ocr_cue": "Возможное OCR-искажение термина; требуется исправленная версия.",
    "unknown_structure": "Структура текста неизвестна; участники не связываются автоматически.",
    "ambiguous_syntax": "Нет однозначной локальной конструкции с двумя участниками.",
    "unlocated_mention": "Позиция упоминания отсутствует, неоднозначна или перекрывается.",
    "missing_participant": "Второй участник не определён отдельным упоминанием.",
    "same_identity": "Участники относятся к одной внешне подтверждённой идентичности.",
    "missing_quote": "Цитата отсутствует; проверка смысла отложена.",
    "ambiguous_quote": "Повторяющаяся цитата не имеет проверенных координат.",
    "long_record": "Фрагмент слишком длинный для локальной грамматики.",
    "syntax_collision": "Служебная последовательность в тексте не интерпретируется как участник.",
    "hypothetical_claim": "Источник содержит предположение, а не прямое утверждение родства.",
    "missing_relation_cue": "В цитате нет указания на заявленный тип родства.",
    "record_boundary": "Участники принадлежат разным или неоднозначным исходным записям.",
    "ambiguous_record_head": "В исходной записи нет единственного установленного главы двора.",
    "contradictory_record_role": "Роль участника исходной записи имеет противоречащие сведения.",
}
# Predicate means: subject's father/parent/etc is related_mention_id.
# child/adoptive_child instead name the subject's child. Never resolve fact.value as an ID.
FACT_ROLES = {
    "father": ("parent", True, "male"),
    "mother": ("parent", True, "female"),
    "parent": ("parent", True, "unknown"),
    "child": ("parent", False, "unknown"),
    "biological_parent": ("parent", True, "unknown"),
    "biological_child": ("parent", False, "unknown"),
    "adoptive_parent": ("adoptive_parent", True, "unknown"),
    "adoptive_child": ("adoptive_parent", False, "unknown"),
    "spouse": ("spouse", False, "unknown"),
    "husband": ("spouse", True, "male"),
    "wife": ("spouse", True, "female"),
    "sibling": ("sibling", False, "unknown"),
    "brother": ("sibling", True, "male"),
    "sister": ("sibling", True, "female"),
}


def _validated(context):
    return RelationshipContext.model_validate(context.model_dump())


def _participant(dataset, mention_id, *, sex="unknown", basis=None):
    if mention_id is None:
        return Participant(unresolved_reason="Нет однозначного упоминания участника")
    mention = next(m for m in dataset.mentions if m.id == mention_id)
    if mention.name.precision in {"unknown", "range"} or not mention.name.value:
        return Participant(
            mention_id=mention_id,
            label=mention.original_text,
            unresolved_reason="Имя участника не определено исходным упоминанием",
        )
    # Sex is literal contextual information, never a deduction from the name.
    sex_facts = [
        f
        for f in dataset.facts
        if f.subject_id == mention_id
        and f.predicate == "sex"
        and f.value.precision == "exact"
        and not f.contradicts_ids
    ]
    sexes = {
        {
            "мужской": "male",
            "муж.": "male",
            "male": "male",
            "женский": "female",
            "жен.": "female",
            "female": "female",
        }.get(normalize(f.value.value or ""), "unknown")
        for f in sex_facts
    } - {"unknown"}
    bases = ()
    if len(sexes) == 1:
        known = next(iter(sexes))
        # Conflicting contextual sex remains unknown.
        if sex not in {"unknown", known}:
            sex = "unknown"
        else:
            sex = known
            bases = tuple(sorted(f.id for f in sex_facts))
    elif len(sexes) > 1:
        sex = "unknown"
    if sex != "unknown" and not bases:
        bases = (basis,) if basis else ()
    if not bases:
        sex = "unknown"
    identity = next(
        (i for i in sorted(dataset.identities, key=lambda i: i.id) if mention_id in i.mention_ids),
        None,
    )
    return Participant(
        kind="confirmed_identity" if identity else "mention",
        mention_id=mention_id,
        identity_id=identity.id if identity else None,
        person_id=identity.person_id if identity else None,
        label=mention.name.original or mention.original_text,
        sex=sex,
        sex_basis_ids=bases,
    )


def _ref(dataset, version, *, quote, start=None, end=None, mentions=(), facts=()):
    snapshot = dataset.source_snapshot
    # The current C-01 dataset has a single optional source snapshot.
    if snapshot and snapshot.get("id") != version.source_id:
        snapshot = None
    return ProvenanceRef(
        source_id=version.source_id,
        document_id=version.document_id,
        page_id=version.page_id,
        input_version_id=version.id,
        text_sha256=version.sha256,
        extraction_version_id=dataset.extraction_version_id,
        artifact_sha256=dataset.artifact_sha256,
        source_snapshot_sha256=digest(snapshot) if snapshot else None,
        archive_description=snapshot.get("archive_description") if snapshot else None,
        source_url=snapshot.get("url") if snapshot else None,
        quote=quote,
        start=start,
        end=end,
        mention_ids=tuple(sorted(set(mentions))),
        fact_ids=tuple(sorted(set(facts))),
    )


def _make_evidence(
    dataset,
    version,
    subject_id,
    object_id,
    spec,
    *,
    quote,
    start,
    end,
    rule,
    context_sha256,
    context_mention_ids=(),
    context_fact_ids=(),
    term=None,
    reasons=(),
    fact=None,
    sex_a="unknown",
    sex_b="unknown",
):
    refs = (
        _ref(
            dataset,
            version,
            quote=quote,
            start=start,
            end=end,
            mentions=tuple(mid for mid in (subject_id, object_id, *context_mention_ids) if mid),
            facts=(*context_fact_ids, *((fact.id,) if fact else ())),
        ),
    )
    # Event identity is a documented occurrence, never an undated pair-wide marriage.
    if spec.kind == "spouse" and spec.event_id is None:
        event_start, event_end, parsed_spec = _event_span(
            dataset, version, start, end, subject_id, object_id
        )
        if parsed_spec is not None:
            spec = parsed_spec
        spec = RelationshipSpec.model_validate(
            {
                **spec.model_dump(),
                "event_id": "marriage_"
                + digest(
                    [
                        version.id,
                        version.sha256,
                        event_start,
                        event_end,
                        quote if event_start is None else None,
                    ]
                )[:32],
            }
        )
    seed = [
        ALGORITHM_VERSION,
        context_sha256,
        rule,
        subject_id,
        object_id,
        spec.model_dump(mode="json"),
        refs[0].model_dump(mode="json"),
    ]
    eid = "evidence_" + digest(seed)[:32]
    a = _participant(dataset, subject_id, sex=sex_a, basis=fact.id if fact else eid)
    b = _participant(dataset, object_id, sex=sex_b, basis=fact.id if fact else eid)
    reasons = list(reasons)
    if a.person_id and a.person_id == b.person_id:
        reasons.append("same_identity")
    if a.kind == "unresolved" or b.kind == "unresolved":
        reasons.append("missing_participant")
    reasons = tuple(sorted(set(reasons)))
    foster = spec.adoption_basis == "foster_term"
    contradictory = bool(fact and fact.contradicts_ids)
    explanations = [EXPLANATIONS.get(reason, reason) for reason in reasons]
    explanations.append(
        "Предположение источника сохранено без подтверждения участников."
        if "hypothetical_claim" in reasons
        else "Входное утверждение не подтверждено формулировкой родства в цитате."
        if "missing_relation_cue" in reasons
        else "Прямое указание в источнике; участники остаются отдельными упоминаниями."
    )
    if spec.kind == "parent":
        explanations.append(
            "Тип родительства не установлен."
            if spec.parentage == "unknown"
            else "Биологическое родительство явно указано структурированным фактом."
        )
    if foster:
        explanations.append(
            "Термин «приёмный» сохранён; юридическое усыновление этим термином не доказано."
        )
    if contradictory:
        explanations.append("В исходных фактах отмечено противоречие; требуется проверка.")
    return RelationshipEvidence(
        id=eid,
        evidence_type="indirect"
        if {"hypothetical_claim", "missing_relation_cue"}.intersection(reasons)
        else "direct",
        context_sha256=context_sha256,
        subject=a,
        object=b,
        relationship=spec,
        source_refs=refs,
        original_term=term,
        rule=rule,
        uncertain=bool(reasons) or foster or contradictory,
        negated="negation" in reasons,
        contradictory=contradictory,
        unresolved_reasons=reasons,
        explanations=tuple(explanations),
    )


def _locations(dataset, version):
    """Only validated spans or a single unambiguous literal occurrence."""
    locations = []
    missing = set()
    spans = {s.entity_id: s for s in dataset.spans if s.input_version_id == version.id}
    peer_counts = Counter(
        m.name.original or m.original_text
        for m in dataset.mentions
        if version.id in m.input_version_ids
    )
    for mention in sorted(dataset.mentions, key=lambda m: m.id):
        if version.id not in mention.input_version_ids:
            continue
        span = spans.get(mention.id)
        literal = mention.name.original or mention.original_text
        if not literal:
            missing.add(mention.id)
            continue
        if span:
            region = version.text[span.start : span.end]
            hits = list(re.finditer(rf"(?<!\w){re.escape(literal)}(?!\w)", region))
            if len(hits) == 1:
                locations.append(
                    (span.start + hits[0].start(), span.start + hits[0].end(), mention.id)
                )
            else:
                missing.add(mention.id)
        else:
            hits = list(re.finditer(rf"(?<!\w){re.escape(literal)}(?!\w)", version.text))
            if len(hits) == peer_counts[literal] == 1:
                locations.append((hits[0].start(), hits[0].end(), mention.id))
            else:
                missing.add(mention.id)
    locations.sort()
    overlaps = set()
    furthest_end, furthest_mid = -1, None
    for start, end, mid in locations:
        if start < furthest_end:
            overlaps.update((mid, furthest_mid))
        if end > furthest_end:
            furthest_end, furthest_mid = end, mid
    return [loc for loc in locations if loc[2] not in overlaps], missing | overlaps


def _event_span(dataset, version, start, end, a, b):
    """Use a common clause only when that entire clause is an explicit marriage pair.

    Two distinct events in a complex sentence keep their own source spans.
    """
    if start is None:
        return start, end, None
    left = max(version.text.rfind(c, 0, start) for c in ".;!?\n") + 1
    right = min(
        [p + 1 for c in ".;!?\n" if (p := version.text.find(c, start)) >= 0] or [len(version.text)]
    )
    while left < right and version.text[left].isspace():
        left += 1
    if end > right:
        return start, end, None
    locations, _ = _locations(dataset, version)
    here = [loc for loc in locations if left <= loc[0] and loc[1] <= right]
    text = version.text[left:right]
    for index in reversed(range(len(here))):
        lo, hi, _ = here[index]
        text = text[: lo - left] + f"@{index}@" + text[hi - left :]
    if re.search(r"@\d+@", version.text[left:right]):
        return start, end, None
    parsed = parse(text)
    if len(parsed) == 1:
        item = parsed[0]
        if item.spec.kind == "spouse" and {here[item.a][2], here[item.b][2]} == {a, b}:
            return left, right, item.spec
    return start, end, None


def _text_evidence(context, fingerprint):
    dataset = context.dataset
    for version in sorted(dataset.inputs, key=lambda v: v.id):
        if version.id in dataset.semantic_windows:
            continue  # The source-bound Semantic proposals are the only automatic input for this page.
        locations, missing = _locations(dataset, version)
        starts = [loc[0] for loc in locations]
        covered = []
        for fact in dataset.facts:
            if fact.predicate not in FACT_ROLES or version.id not in fact.depends_on_ids:
                continue
            for ref in fact.source_refs:
                if (ref.source_id, ref.document_id, ref.page_id) != (
                    version.source_id,
                    version.document_id,
                    version.page_id,
                ):
                    continue
                a, b = _fact_span(dataset, fact, version, ref.quote)
                if a is not None:
                    covered.append((a, b, FACT_ROLES[fact.predicate][0]))
        scopes = memberships(dataset, version)
        for start, end in text_units(dataset, version, locations):
            while start < end and version.text[start].isspace():
                start += 1
            if start == end:
                continue
            quote = version.text[start:end]
            normalized = normalize(quote)
            ocr = bool(re.search(r"(?<!\w)(?:cын|жепа|сыи)(?!\w)", normalized))
            if not next(cue_matches(quote), None) and not ocr:
                continue
            reasons = list(guard_reasons(quote))
            if re.search(r"@\d+@", quote):
                reasons.append("syntax_collision")
            prefix = version.text[:start]
            if _inside_quote(prefix):
                reasons.append("reported_claim")
            if context.text_structure == "unknown":
                reasons.append("unknown_structure")
            if end - start > 800:
                reasons.append("long_record")
            here = [
                loc
                for loc in locations[bisect_left(starts, start) : bisect_left(starts, end)]
                if loc[1] <= end
            ]
            if any(mid in scopes for _, _, mid in here) and not same_record(
                scopes, [mid for _, _, mid in here]
            ):
                reasons.append("record_boundary")
            # Unlocated names may participate in this clause; abstain if a literal is present.
            if any(
                (m.name.original or m.original_text) in quote
                for m in dataset.mentions
                if m.id in missing
            ):
                reasons.append("unlocated_mention")
            replaced = quote
            for index in reversed(range(len(here))):
                lo, hi, _ = here[index]
                replaced = replaced[: lo - start] + f"@{index}@" + replaced[hi - start :]
            parsed = parse(replaced) if not reasons else ()
            if parsed:
                for item in parsed:
                    yield _make_evidence(
                        dataset,
                        version,
                        here[item.a][2],
                        here[item.b][2],
                        item.spec,
                        quote=quote,
                        start=start,
                        end=end,
                        rule="text:anchored-pair",
                        context_sha256=fingerprint,
                        term=_original_term(quote, item.role),
                        sex_a=item.sex_a,
                        sex_b=item.sex_b,
                    )
            else:
                kinds = {
                    "parent" if cue.group() == "родители" else describe_role(cue.group())[0].kind
                    for cue in cue_matches(quote)
                }
                content_end = start + len(quote.rstrip(" .;!?\r\n"))
                if any(
                    a <= start and content_end <= b and kinds == {kind} for a, b, kind in covered
                ):
                    # The fact path retains the same source cue, including unresolved
                    # endpoints and guards. Do not duplicate its incomplete text parse.
                    continue
                # Keep a cue, not an invented subject/object mapping. Even one nearby
                # name is not assumed to be the subject of an ambiguous phrase.
                reasons.append("ambiguous_syntax")
                cue = next(cue_matches(quote), None)
                role = cue.group() if cue else "сын" if ocr else ""
                spec = (
                    describe_role(role)[0]
                    if role not in {"родители", "венчались", "вступили в брак", ""}
                    else RelationshipSpec(kind="parent" if role == "родители" else "spouse")
                )
                yield _make_evidence(
                    dataset,
                    version,
                    None,
                    None,
                    spec,
                    quote=quote,
                    start=start,
                    end=end,
                    rule="text:unresolved-cue",
                    context_sha256=fingerprint,
                    context_mention_ids=tuple(mid for _, _, mid in here)
                    + tuple(
                        m.id
                        for m in dataset.mentions
                        if m.id in missing and (m.name.original or m.original_text) in quote
                    ),
                    term=_original_term(quote, role),
                    reasons=reasons,
                )


def _inside_quote(prefix):
    return (
        prefix.count("«") > prefix.count("»")
        or prefix.count('"') % 2
        or prefix.count("“") > prefix.count("”")
        or prefix.count("„") > prefix.count("“")
    )


def _original_term(quote, normalized_term):
    # Normalization can delete hard signs; locate original terms token by token.
    words = list(re.finditer(r"[\w]+", quote))
    count = len(normalized_term.split())
    for i in range(len(words) - count + 1):
        raw = quote[words[i].start() : words[i + count - 1].end()]
        if normalize(raw) == normalized_term or (
            len(quote) <= 2000 and canonical_roles(raw) == normalized_term
        ):
            return raw
    return None


def _fact_span(dataset, fact, version, quote):
    span = next(
        (s for s in dataset.spans if s.entity_id == fact.id and s.input_version_id == version.id),
        None,
    )
    if span and version.text[span.start : span.end] == quote:
        return span.start, span.end
    if quote:
        matches = list(re.finditer(re.escape(quote), version.text))
        if len(matches) == 1:
            return matches[0].span()
    return None, None


def _fact_evidence(context, fingerprint):
    dataset = context.dataset
    inputs = {v.id: v for v in dataset.inputs}
    scopes_by_version = {
        v.id: memberships(dataset, v)
        for v in dataset.inputs
        if v.id not in dataset.semantic_windows
    }
    for fact in sorted(dataset.facts, key=lambda f: f.id):
        if fact.predicate not in FACT_ROLES:
            continue
        kind, inverse, sex = FACT_ROLES[fact.predicate]
        spec = RelationshipSpec(
            kind=kind,
            parentage="biological" if fact.predicate.startswith("biological_") else "unknown",
            adoption_basis="explicit_adoption" if kind == "adoptive_parent" else "unspecified",
            marital_status="historical" if kind == "spouse" else "unspecified",
        )
        a, b = fact.subject_id, fact.related_mention_id
        if inverse:
            a, b = b, a
        for source in fact.source_refs:
            for version_id in sorted(set(fact.depends_on_ids).intersection(inputs)):
                if version_id in dataset.semantic_windows:
                    continue
                version = inputs[version_id]
                if (source.source_id, source.document_id) != (
                    version.source_id,
                    version.document_id,
                ):
                    continue
                if (
                    source.page_id not in {None, version.page_id}
                    or source.quote not in version.text
                ):
                    continue
                quote = source.quote or None
                start, end = _fact_span(dataset, fact, version, quote)
                reasons = list(guard_reasons(quote or ""))
                if not quote:
                    reasons.append("missing_quote")
                elif start is None:
                    reasons.append("ambiguous_quote")
                cue_kinds = {
                    "parent" if cue.group() == "родители" else describe_role(cue.group())[0].kind
                    for cue in cue_matches(quote or "")
                }
                if kind not in cue_kinds:
                    reasons.append("missing_relation_cue")
                if context.text_structure == "unknown":
                    reasons.append("unknown_structure")
                scopes = scopes_by_version[version_id]
                if any(mid in scopes for mid in (a, b)) and not same_record(scopes, [a, b]):
                    reasons.append("record_boundary")
                if start is not None:
                    # A fact may quote only a cue. Inspect the enclosing local clause
                    # too, so a tiny span cannot hide negation, reporting or a godparent role.
                    left = max(version.text.rfind(c, 0, start) for c in ".;!?\n") + 1
                    right = min(
                        [p for c in ".;!?\n" if (p := version.text.find(c, end)) >= 0]
                        or [len(version.text)]
                    )
                    reasons.extend(guard_reasons(version.text[left:right]))
                    if _inside_quote(version.text[:left]):
                        reasons.append("reported_claim")
                yield _make_evidence(
                    dataset,
                    version,
                    a,
                    b,
                    spec,
                    quote=quote,
                    start=start,
                    end=end,
                    rule="fact:" + fact.predicate,
                    context_sha256=fingerprint,
                    term=fact.value.original,
                    reasons=reasons,
                    fact=fact,
                    sex_a=sex if inverse else "unknown",
                    sex_b=sex if not inverse else "unknown",
                )


def _semantic_fact_evidence(context, fingerprint):
    """Emit only Semantic edges whose positions and roles replay from frozen source."""
    dataset = context.dataset
    if not dataset.semantic_windows:
        return

    from genealogy_extraction.core import ExtractionRequest
    from genealogy_extraction.semantic import verified_semantic_relations

    from ..models import HistoricalDate

    for version in dataset.inputs:
        if version.id not in dataset.semantic_windows:
            continue
        windows = dataset.semantic_windows[version.id]
        request = ExtractionRequest(
            input_version_id=version.id,
            source_id=version.source_id,
            document_id=version.document_id,
            page_id=version.page_id,
            text=version.text,
        )
        mentions = {m.id: m for m in dataset.mentions if version.id in m.input_version_ids}
        facts = {f.id: f for f in dataset.facts if version.id in f.depends_on_ids}
        spans = {s.entity_id: s for s in dataset.spans if s.input_version_id == version.id}
        verified = verified_semantic_relations(request, windows, mentions, facts, spans)
        dated_events = defaultdict(list)
        divorces = defaultdict(list)
        for fid, other in verified.items():
            fact = facts[fid]
            if fact.related_mention_id == other and fact.predicate == "marriage_date":
                span = spans[fid]
                dated_events[fact.subject_id, other, span.start, span.end].append(fact)
            if fact.related_mention_id == other and fact.predicate == "divorce":
                divorces[fact.subject_id, other].append((fact, spans[fid]))

        for fid, other in sorted(verified.items()):
            fact = facts[fid]
            if fact.related_mention_id != other or fact.predicate not in {
                "parent",
                "biological_parent",
                "adoptive_parent",
                "spouse",
            }:
                continue
            span = spans[fid]
            a, b = fact.subject_id, other
            dates = ()
            former = []
            if fact.predicate != "spouse":
                spec = RelationshipSpec(
                    kind="adoptive_parent" if fact.predicate == "adoptive_parent" else "parent",
                    parentage="biological" if fact.predicate == "biological_parent" else "unknown",
                    adoption_basis="explicit_adoption"
                    if fact.predicate == "adoptive_parent"
                    else "unspecified",
                )
                a, b = b, a  # Semantic's child-to-parent claim becomes a parent-to-child edge.
            else:
                dates = dated_events.get((a, b, span.start, span.end), ())
                values = {date.value.value for date in dates}
                supported = dates[0] if len(values) == 1 else None
                former = [
                    item
                    for item, proof in divorces[a, b]
                    if proof.start == span.start and proof.end > span.end
                ]
                spec = RelationshipSpec(
                    kind="spouse",
                    marital_status="former" if former else "historical",
                    event_id="marriage_"
                    + digest([version.id, version.sha256, span.start, span.end])[:32],
                    date=HistoricalDate(**supported.value.model_dump())
                    if supported
                    else HistoricalDate(),
                )
            yield _make_evidence(
                dataset,
                version,
                a,
                b,
                spec,
                quote=version.text[span.start : span.end],
                start=span.start,
                end=span.end,
                rule="semantic:" + fact.predicate,
                context_sha256=fingerprint,
                context_fact_ids=tuple(item.id for item in [*dates, *former]),
                reasons=("unknown_structure",) if context.text_structure == "unknown" else (),
                term=fact.value.original,
                fact=fact,
            )


def _record_evidence(context, fingerprint):
    """Explicit roles in existing records feed the existing evidence/scoring mechanism."""
    dataset = context.dataset
    for version in sorted(dataset.inputs, key=lambda item: item.id):
        scopes = memberships(dataset, version)
        if not scopes:
            continue
        locations, _ = _locations(dataset, version)
        located = {mid: (a, b) for a, b, mid in locations}
        roles = defaultdict(lambda: defaultdict(list))
        local = [f for f in dataset.facts if version.id in f.depends_on_ids]
        for fact in local:
            groups = scopes.get(fact.subject_id, set())
            if (
                fact.predicate == "record_role"
                and fact.value.precision == "exact"
                and len(groups) == 1
            ):
                roles[next(iter(groups))][fact.value.value].append(fact)

        def emit(
            a,
            b,
            spec,
            facts,
            rule,
            term,
            reasons=(),
            sex_a="unknown",
            sex_b="unknown",
            candidates=(),
            version=version,
            located=located,
        ):
            bounds = [located[mid] for mid in (a, b, *candidates) if mid in located]
            for fact in facts:
                for ref in fact.source_refs:
                    if (ref.source_id, ref.document_id, ref.page_id) == (
                        version.source_id,
                        version.document_id,
                        version.page_id,
                    ):
                        start, end = _fact_span(dataset, fact, version, ref.quote)
                        if start is not None:
                            bounds.append((start, end))
            if not bounds:
                return None
            start, end = min(x[0] for x in bounds), max(x[1] for x in bounds)
            quote = version.text[start:end]
            guards = [*reasons, *guard_reasons(quote)]
            if any(fact.contradicts_ids for fact in facts):
                guards.append("contradictory_record_role")
            if end - start > 2000:
                guards.append("long_record")
            if _inside_quote(version.text[:start]):
                guards.append("reported_claim")
            if context.text_structure == "unknown":
                guards.append("unknown_structure")
            return _make_evidence(
                dataset,
                version,
                a,
                b,
                spec,
                quote=quote,
                start=start,
                end=end,
                rule=rule,
                term=term,
                context_sha256=fingerprint,
                reasons=guards,
                sex_a=sex_a,
                sex_b=sex_b,
                context_mention_ids=candidates,
                context_fact_ids=tuple(f.id for f in facts),
            )

        for mid, groups in sorted(scopes.items()):
            if mid not in located or len(groups) != 1:
                continue
            group = next(iter(groups))
            start, end = located[mid]
            left = max(version.text.rfind(c, 0, start) for c in "\n.;!?") + 1
            prefix = version.text[left:start]
            matched = HEAD_ROLE.fullmatch(canonical_roles(prefix))
            if not matched:
                continue
            spec, child, sex = describe_role(matched["role"])
            heads = [
                f
                for f in roles[group]["head"]
                if f.subject_id != mid
                and f.subject_id in located
                and any(
                    re.search(r"глава\s+двора|хозяин", normalize(ref.quote))
                    for ref in f.source_refs
                )
            ]
            membership = [
                f
                for f in local
                if f.subject_id == mid
                and f.predicate in {"record_member", "household_member"}
                and f.value.value == group
            ]
            # A source field already resolved by EXT-04 is consumed through its fact.
            if len(heads) == 1 and any(
                f.related_mention_id == heads[0].subject_id
                and f.subject_id == mid
                and f.predicate in FACT_ROLES
                and FACT_ROLES[f.predicate][0] == spec.kind
                for f in local
            ):
                continue
            if len(heads) == 1:
                head = heads[0].subject_id
                a, b = (head, mid) if child else (mid, head)
                # Include the actual role field even though EXT-04 did not need a new Fact.
                item = emit(
                    a,
                    b,
                    spec,
                    [*heads, *membership],
                    "record:explicit-head-role",
                    _original_term(prefix, matched["role"]),
                    sex_a=sex if not child else "unknown",
                    sex_b=sex if child else "unknown",
                )
                if item:
                    yield item
            else:
                item = emit(
                    None,
                    None,
                    spec,
                    [*heads, *membership],
                    "record:unresolved-head-role",
                    _original_term(prefix, matched["role"]),
                    reasons=("ambiguous_record_head",),
                    candidates=(mid, *(f.subject_id for f in heads)),
                )
                if item:
                    yield item

        for _group, by_role in sorted(roles.items()):
            if len(by_role["groom"]) != 1 or len(by_role["bride"]) != 1:
                continue
            groom, bride = by_role["groom"][0], by_role["bride"][0]
            a, b = groom.subject_id, bride.subject_id
            events = [
                f
                for f in local
                if f.subject_id in {a, b}
                and f.predicate == "marriage_event"
                and f.value.precision == "exact"
                and any(
                    re.search(r"\b(?:брак|венчание)\b", normalize(ref.quote))
                    for ref in f.source_refs
                )
            ]
            if {f.subject_id for f in events} != {a, b} or a not in located or b not in located:
                continue
            item = emit(
                a,
                b,
                RelationshipSpec(kind="spouse", marital_status="historical"),
                [groom, bride, *events],
                "record:metric-marriage",
                next(
                    (
                        _original_term(ref.quote, term)
                        for f in events
                        for ref in f.source_refs
                        for term in ("брак", "венчание")
                        if _original_term(ref.quote, term)
                    ),
                    None,
                ),
            )
            if item:
                yield item


def _proposals(evidence, context, fingerprint):
    groups = defaultdict(list)
    for item in evidence:
        if not item.can_propose:
            continue
        a, b = item.subject, item.object
        if item.relationship.kind in {"spouse", "sibling"} and a.key > b.key:
            a, b = b, a
        semantic_key = item.relationship.model_dump(mode="json")
        if item.relationship.kind == "spouse":
            # An unknown date in one assertion does not create a second event.
            semantic_key.pop("date")
        key = digest([a.key, b.key, semantic_key])
        groups[key].append((item, a, b))
    results = []
    for key, group in sorted(groups.items()):
        group.sort(key=lambda entry: entry[0].id)
        items = [entry[0] for entry in group]
        a, b = group[0][1:]

        # Collect explicit sex evidence from all descriptions of a symmetric pair.
        def enriched(endpoint, items=items):
            peers = [
                p
                for item in items
                for p in (item.subject, item.object)
                if p.key == endpoint.key and p.sex != "unknown"
            ]
            sexes = {p.sex for p in peers}
            if len(sexes) == 1:
                return Participant.model_validate(
                    {
                        **endpoint.model_dump(),
                        "sex": next(iter(sexes)),
                        "sex_basis_ids": sorted({bid for p in peers for bid in p.sex_basis_ids}),
                    }
                )
            if len(sexes) > 1:
                return Participant.model_validate(
                    {
                        **endpoint.model_dump(),
                        "sex": "unknown",
                        "sex_basis_ids": [],
                    }
                )
            return endpoint

        a, b = enriched(a), enriched(b)
        refs = {
            digest(ref.model_dump(mode="json")): ref for item in items for ref in item.source_refs
        }
        negatives = []
        spec = items[0].relationship
        if spec.kind == "spouse":
            dates = {
                digest(item.relationship.date.model_dump(mode="json")): item.relationship.date
                for item in items
                if item.relationship.date.precision != "unknown"
            }
            if len(dates) == 1:
                spec = RelationshipSpec.model_validate(
                    {**spec.model_dump(), "date": next(iter(dates.values()))}
                )
            elif len(dates) > 1:
                from ..models import HistoricalDate

                spec = RelationshipSpec.model_validate(
                    {**spec.model_dump(), "date": HistoricalDate()}
                )
                negatives.append("Свидетельства содержат разные даты одного брачного события.")
        if any(item.contradictory for item in items):
            negatives.append("Исходное утверждение имеет противоречащие факты.")
        if any(item.relationship.adoption_basis == "foster_term" for item in items):
            negatives.append("Юридическое усыновление не доказано термином «приёмный».")
        results.append(
            RelationshipProposal(
                id="relationship_" + key[:32],
                subject=a,
                object=b,
                relationship=spec,
                direction={
                    "parent": "parent_to_child",
                    "adoptive_parent": "adoptive_parent_to_child",
                    "spouse": "symmetric",
                    "sibling": "symmetric",
                }[items[0].relationship.kind],
                confidence_percent=60 if negatives else 85,
                positives=("Явное локальное указание или структурированный факт с ID участников.",),
                negatives=tuple(negatives),
                explanations=tuple(dict.fromkeys(x for item in items for x in item.explanations)),
                source_refs=tuple(refs[k] for k in sorted(refs)),
                evidence_ids=tuple(item.id for item in items),
                input_version_ids=tuple(sorted({ref.input_version_id for ref in refs.values()})),
                current=context.dataset.input_status == "available",
                context_sha256=fingerprint,
            )
        )
    return tuple(results)


def _direct_evidence(context, fingerprint):
    return chain(
        _text_evidence(context, fingerprint),
        _fact_evidence(context, fingerprint),
        _semantic_fact_evidence(context, fingerprint),
        _record_evidence(context, fingerprint),
    )


def extract_direct_evidence(context: RelationshipContext) -> RelationshipResult:
    """Pure offline API. Scores are documented heuristics, never probabilities."""
    context = _validated(context)
    fingerprint = context.sha256
    evidence = {e.id: e for e in _direct_evidence(context, fingerprint)}
    ordered = tuple(evidence[k] for k in sorted(evidence))
    return RelationshipResult(
        context_sha256=fingerprint,
        evidence=ordered,
        proposals=_proposals(ordered, context, fingerprint),
        unresolved=tuple(item for item in ordered if not item.can_propose),
        limitations=(
            "Только ограниченная локальная грамматика; нет косвенного вывода и разрешения местоимений.",
            "85/60 — эвристические баллы правил, не вероятность и не измеренная точность.",
            "SHA оболочки артефакта доверяется проверенному DTO API; байты оболочки здесь недоступны.",
            *context.dataset.limitations,
        ),
    )


def verify_provenance(evidence: RelationshipEvidence, context: RelationshipContext) -> bool:
    """Replay against verified inputs, including exact quotes, offsets, IDs and checksums.

    This verifies local reproducibility, not archival authenticity or researcher identity.
    A forged field or an input revision raises ValueError.
    """
    evidence = RelationshipEvidence.model_validate(evidence.model_dump())
    replay = extract_direct_evidence(context)
    expected = next((item for item in replay.evidence if item.id == evidence.id), None)
    if expected != evidence:
        raise ValueError("Evidence differs from reproducible verified source context")
    return True


def refresh_current(
    proposal: RelationshipProposal, context: RelationshipContext, *, config=None
) -> RelationshipProposal:
    """Invalidate source/config basis without moving a human decision to a new revision."""
    context = _validated(context)
    return type(proposal).model_validate(
        {
            **proposal.model_dump(exclude={"is_low_confidence", "is_publishable"}),
            "current": proposal.context_sha256 == context.sha256
            and context.dataset.input_status == "available"
            and (
                config is None
                or getattr(proposal, "config_sha256", None)
                == digest(config.model_dump(mode="json"))
            ),
        }
    )
