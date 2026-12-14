"""Rehydrate only an authenticated worker artifact from the same frozen job input."""

from genealogy_extraction.qwen import QwenInvalidOutput
from genealogy_extraction.qwen_extraction import Projection, fact_signature


def context_key(review):
    return tuple((item.start, item.end) for item in review.context)


def restore_unit(saved, unit):
    bounds = tuple(unit.ranges)
    headers = tuple((h.start, h.end) for h in unit.part.headers) if unit.part else ()
    reviews = [review for review in saved.reviews if context_key(review) == bounds + headers]
    if unit.part and not reviews:
        # Primary calls that failed in a newspaper unit have no verified projection.
        for record in saved.records:
            if (
                (record.marker.start, record.marker.end)
                == (unit.part.marker.start, unit.part.marker.end)
                and not record.mention_ids
                and set(record.issues)
                & {
                    "qwen_unavailable",
                    "qwen_generation_limit",
                    "qwen_context_exceeded",
                    "qwen_unresolved_output",
                }
            ):
                return None
    if len(reviews) > 1:
        raise QwenInvalidOutput("Ambiguous review checkpoint")
    spans = {span.entity_id: span for span in saved.spans}
    first = Projection()
    for mention in saved.mentions:
        span = spans[mention.id]
        if any(low <= span.start < span.end <= high for low, high in bounds):
            first.mentions[mention.id] = mention, span
    for fact in saved.facts:
        if fact.subject_id not in first.mentions:
            continue
        targets = set(fact.depends_on_ids) - {fact.subject_id, saved.request.input_version_id}
        if not targets <= first.mentions.keys() or len(targets) > 1:
            raise QwenInvalidOutput("Checkpoint dependencies cross a record boundary")
        span = spans[fact.id]
        signature = fact_signature(
            fact.subject_id, fact.predicate, next(iter(targets), None), fact.value
        )
        first.facts[(*signature, span.start, span.end)] = fact, span
    if not reviews or reviews[0].status == "completed":
        first.reviews = reviews
        return first, []
    review = reviews[0]
    # Only the original trigger belongs to this extraction. Alternative proposals
    # from a previous failed Reviewer are never treated as accepted anchors.
    signals = [
        item for item in review.findings if item.code in review.reasons and not item.proposal_ids
    ]
    if not signals:
        raise QwenInvalidOutput("Review checkpoint has no source findings")
    if "rejected_evidence" in review.reasons:
        first.issues.append("Перепроверьте ранее отклонённые сведения по первоисточнику")
    return first, signals


def verify_resume(saved, result):
    previous = {context_key(review): review for review in saved.reviews}
    current = {context_key(review): review for review in result.reviews}
    if (
        not previous.keys() <= current.keys()
        or len(previous) != len(saved.reviews)
        or len(current) != len(result.reviews)
        or any(
            current[key] != review
            for key, review in previous.items()
            if review.status == "completed"
        )
        or not {s.entity_id for s in saved.spans} <= {s.entity_id for s in result.spans}
    ):
        raise QwenInvalidOutput("Checkpoint coverage changed")
