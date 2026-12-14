"""Prepare one source occurrence for a future candidate search, without merging."""

from typing import Literal

from .models import (
    Digest,
    EvidenceSpan,
    Identifier,
    MatchingDataset,
    MentionFacts,
    Model,
    TextVersion,
)
from .names import NormalizedName, RussianNameNormalizer


class TextVersionReference(Model):
    """Reference to an already validated immutable input; full text remains in its artifact."""

    id: Identifier
    sha256: Digest
    source_id: Identifier
    document_id: Identifier
    page_id: Identifier


class PreparedRecord(Model):
    record: MentionFacts
    inputs: tuple[TextVersion | TextVersionReference, ...]
    spans: tuple[EvidenceSpan, ...]
    name: NormalizedName
    surname: NormalizedName
    given_name: NormalizedName
    patronymic: NormalizedName
    dictionary_version: str
    input_status: Literal["available", "stale"]
    extraction_version_id: Identifier | None
    artifact_sha256: Digest | None
    source_snapshot: dict | None
    limitations: tuple[str, ...]


def prepare_record(
    dataset: MatchingDataset, mention_id: str, *, normalizer: RussianNameNormalizer | None = None
) -> PreparedRecord:
    dataset = MatchingDataset.model_validate(dataset.model_dump())
    normalizer = normalizer or RussianNameNormalizer()
    return _prepare_record(dataset, dataset.record(mention_id), normalizer)


def prepare_records(dataset: MatchingDataset, *, normalizer=None) -> tuple[PreparedRecord, ...]:
    """Validate one artifact once and prepare all its occurrences without revalidation per row."""
    dataset = MatchingDataset.model_validate(dataset.model_dump())
    normalizer = normalizer or RussianNameNormalizer()
    grouped = {}
    for fact in dataset.facts:
        grouped.setdefault(fact.subject_id, []).append(fact)
    return tuple(
        _prepare_record(
            dataset, MentionFacts(mention=m, facts=tuple(grouped.get(m.id, ()))), normalizer
        )
        for m in dataset.mentions
    )


def _prepare_record(dataset, record, normalizer):
    mention_id = record.mention.id
    parts = record.mention.parts
    components = {}
    for key in ("surname", "given_name", "patronymic"):
        values = {
            f.value.original
            for f in record.assertions(key)
            if f.value.precision == "exact"
            and not f.contradicts_ids
            and f.value.original
            and f.value.original in record.mention.original_text.split()
        }
        if len(values) == 1 and getattr(parts, key) is None:
            components[key] = values.pop()
    if components:
        parts = parts.model_copy(update=components)
        record = record.model_copy(
            update={"mention": record.mention.model_copy(update={"parts": parts})}
        )
    # name.value may be a corrected/alternative value. Its origin is retained in record.
    raw = record.mention.name.original
    if raw is None:
        raw = record.mention.name.value
    entity_ids = {mention_id, *(f.id for f in record.facts)}
    return PreparedRecord(
        record=record,
        inputs=tuple(v for v in dataset.inputs if v.id in record.mention.input_version_ids),
        spans=tuple(s for s in dataset.spans if s.entity_id in entity_ids),
        name=normalizer.normalize(raw, parts=parts),
        surname=normalizer.normalize(parts.surname, component="surname"),
        given_name=normalizer.normalize(parts.given_name, component="given_name"),
        patronymic=normalizer.normalize(parts.patronymic, component="patronymic"),
        dictionary_version=normalizer.dictionary.version,
        input_status=dataset.input_status,
        extraction_version_id=dataset.extraction_version_id,
        artifact_sha256=dataset.artifact_sha256,
        source_snapshot=dataset.source_snapshot,
        limitations=dataset.limitations,
    )
