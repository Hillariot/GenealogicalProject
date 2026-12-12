"""Add source-verified proposals without deleting primary evidence or deciding identity."""

import copy
from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations

from pydantic import ValidationError

from genealogy_extraction.core import identifier
from genealogy_extraction.evidence_values import name_spans, source_view
from genealogy_extraction.qwen_evidence import (
    RELATIONS,
    EvidenceError,
    RecordProof,
    link_conflicting_values,
    source_ref,
)


@dataclass
class Resolution:
    projection: object
    accepted_ids: list[str] = field(default_factory=list)
    rejected_ids: list[str] = field(default_factory=list)
    reasons: Counter = field(default_factory=Counter)


def _target(fact, mentions):
    targets = set(fact.depends_on_ids).intersection(mentions) - {fact.subject_id}
    return next(iter(targets)) if len(targets) == 1 else None


def _signature(fact, mentions):
    value = fact.value
    if fact.predicate in RELATIONS:
        target = _target(fact, mentions)
        endpoints = (fact.subject_id, target)
        predicate = fact.predicate
        if predicate in {"spouse", "sibling"}:
            endpoints = tuple(sorted(endpoints))
        if predicate == "child":
            predicate, endpoints = "parent", endpoints[::-1]
        if predicate == "adoptive_child":
            predicate, endpoints = "adoptive_parent", endpoints[::-1]
        return predicate, endpoints
    return (
        fact.subject_id,
        fact.predicate,
        value.precision,
        value.value,
        value.earliest,
        value.latest,
        value.original if value.precision == "unknown" else None,
    )


def link_source_conflicts(facts, mentions):
    link_conflicting_values(facts)
    for left, right in combinations(facts, 2):
        if (
            left.subject_id == right.subject_id
            and left.predicate == right.predicate
            and left.predicate in {"given_name", "surname", "patronymic"}
            and left.value.precision == right.value.precision == "exact"
            and source_view(left.value.value) != source_view(right.value.value)
        ):
            if right.id not in left.contradicts_ids:
                left.contradicts_ids.append(right.id)
            if left.id not in right.contradicts_ids:
                right.contradicts_ids.append(left.id)
    relations = [f for f in facts if f.predicate in RELATIONS]
    for left, right in combinations(relations, 2):
        a, b = _target(left, mentions), _target(right, mentions)
        same_direction = (left.subject_id, a) == (right.subject_id, b)
        conflict = (
            left.subject_id == right.subject_id
            and a != b
            and left.predicate == right.predicate
            and left.predicate in {"father", "mother"}
        ) or (
            same_direction
            and (
                {left.predicate, right.predicate} == {"father", "mother"}
                or bool({left.predicate, right.predicate} & {"father", "mother", "parent"})
                and bool({left.predicate, right.predicate} & {"child", "spouse", "sibling"})
            )
        )
        if conflict:
            if right.id not in left.contradicts_ids:
                left.contradicts_ids.append(right.id)
            if left.id not in right.contradicts_ids:
                right.contradicts_ids.append(left.id)


def resolve_review(request, unit, primary, reviewed):
    # Local DTOs contain proposed extraction only. Researcher decisions live in the
    # existing immutable API/graph stores and are never inputs or writes of this resolver.
    from genealogy_extraction.qwen_extraction import ModelFact, project_fact
    from genealogy_extraction.reviewer import select_review

    suspect_ids = {
        eid
        for signal in select_review(request, unit, reviewed)
        if signal.code in {"suspicious_person", "inconsistent_name_component"}
        for eid in signal.entity_ids
    }
    merged = copy.deepcopy(primary)
    outcome = Resolution(merged)
    aliases = {}
    for mid, (mention, span) in reviewed.mentions.items():
        valid = (
            any(low <= span.start < span.end <= high for low, high in unit.ranges)
            and mention.original_text == request.text[span.start : span.end]
            and mention.source_refs == [source_ref(request, mention.original_text)]
            and mid == identifier(request, "person", span.start, span.end)
            and mention.person_id is None
        )
        if not valid:
            outcome.rejected_ids.append(mid)
            outcome.reasons["invalid_mention_evidence"] += 1
            continue
        if mid in suspect_ids and mid not in primary.mentions:
            outcome.rejected_ids.append(mid)
            outcome.reasons["suspicious_new_person"] += 1
            continue
        overlaps = [
            (eid, old, anchor)
            for eid, (old, anchor) in merged.mentions.items()
            if max(span.start, anchor.start) < min(span.end, anchor.end)
        ]
        if overlaps:
            if len(overlaps) == 1:
                eid, old, anchor = overlaps[0]
                outer, inner = (
                    (mention, old)
                    if span.start <= anchor.start and anchor.end <= span.end
                    else (old, mention)
                )
                if list(name_spans(outer.original_text, inner.original_text)):
                    aliases[mid] = eid
                    outcome.reasons["same_occurrence"] += 1
                    # Preserve existing IDs, source spans and manual decision references.
                    # A different full-name rendering remains visible in reviews for a researcher.
                    if (span.start, span.end) != (anchor.start, anchor.end):
                        outcome.rejected_ids.append(mid)
                        outcome.reasons["name_change_requires_researcher"] += 1
                    continue
            outcome.rejected_ids.append(mid)
            outcome.reasons["ambiguous_overlap"] += 1
            continue
        aliases[mid] = mid
        merged.mentions[mid] = copy.deepcopy((mention, span))
        outcome.accepted_ids.append(mid)
    proof = RecordProof(request, unit, {mid: span for mid, (_, span) in merged.mentions.items()})
    mentions = {mid: m for mid, (m, _) in merged.mentions.items()}
    for fact, span in reviewed.facts.values():
        try:
            if fact.id in suspect_ids and not any(
                old.id == fact.id for old, _ in primary.facts.values()
            ):
                raise EvidenceError("Unsubstantiated name component")
            subject = aliases.get(fact.subject_id)
            old_target = _target(fact, reviewed.mentions) if fact.predicate in RELATIONS else None
            target = aliases.get(old_target) if old_target else None
            if (
                not subject
                or fact.status != "proposed"
                or fact.predicate in RELATIONS
                and (not target or target == subject)
            ):
                raise EvidenceError("Unresolved participant")
            if not any(low <= span.start < span.end <= high for low, high in unit.ranges):
                raise EvidenceError("Evidence outside the record")
            quote = request.text[span.start : span.end]
            if fact.source_refs != [source_ref(request, quote)]:
                raise EvidenceError("Source differs")
            item = ModelFact(
                subject=subject,
                predicate=fact.predicate,
                value=fact.value.original or fact.value.value or "",
                quote=quote[:1500],
                related=target,
                confidence=fact.confidence,
            )
            # The generated-JSON quote cap does not limit an artifact span expanded
            # by project_fact to include a distant, explicitly scoped subject.
            item = item.model_copy(update={"quote": quote})
            key, (candidate, location) = project_fact(
                request,
                unit,
                item,
                mentions[subject],
                mentions.get(target),
                proof,
                span.start,
                span.end,
            )
            signature = _signature(candidate, mentions)
            if any(
                _signature(old, mentions) == signature
                and max(old_span.start, location.start) < min(old_span.end, location.end)
                for old, old_span in merged.facts.values()
            ):
                outcome.reasons["duplicate_fact"] += 1
                continue
            merged.facts.setdefault(key, (candidate, location))
            outcome.accepted_ids.append(candidate.id)
        except (EvidenceError, ValidationError):
            outcome.rejected_ids.append(fact.id)
            outcome.reasons["unverifiable_fact"] += 1
    link_source_conflicts([fact for fact, _ in merged.facts.values()], merged.mentions)
    return outcome
