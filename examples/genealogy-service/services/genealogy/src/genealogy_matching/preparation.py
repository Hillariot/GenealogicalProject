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


class PreparedRecord(Model):
    record: MentionFacts
    inputs: tuple[TextVersion, ...]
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
    record = dataset.record(mention_id)
    parts = record.mention.parts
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
