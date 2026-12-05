"""Experimental batching with independent evidence scopes."""

from pydantic import BaseModel, ConfigDict, Field

from genealogy_extraction.qwen_extraction import (
    EXTRACTION_PROMPT,
    NEWSPAPER_PROMPT,
    ExtractedRecord,
    project,
)

from hybrid_extractor import NEWSPAPER_EXTENSION


class BatchRecord(ExtractedRecord):
    record_id: str


class BatchResult(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True
    )

    records: list[BatchRecord] = Field(
        min_length=1, max_length=4
    )


def header_key(unit):
    if not unit.part:
        return ()

    return tuple(
        (h.start, h.end)
        for h in unit.part.headers
    )


def eligible(request, unit):
    return (
        request.document_type == "newspaper"
        and request.structure is None
        and not request.fragments
        and not unit.review_only
        and unit.part is not None
        and not unit.part.issues
        and not unit.part.continued
    )


def unit_size(unit):
    return (
        sum(b - a for a, b in unit.ranges)
        + sum(b - a for a, b in header_key(unit))
    )


def plan_batches(
    request,
    units,
    *,
    max_records=4,
    max_chars=1000,
):
    batches = []
    current = []
    size = 0

    for index, unit in enumerate(units, 1):

        cost = unit_size(unit)

        if (
            not eligible(request, unit)
            or cost > max_chars
        ):
            if current:
                batches.append(current)
                current = []
                size = 0

            batches.append([(index, unit)])
            continue

        incompatible = (
            current
            and header_key(current[-1][1])
            != header_key(unit)
        )

        if current and (
            incompatible
            or len(current) >= max_records
            or size + cost > max_chars
        ):
            batches.append(current)
            current = []
            size = 0

        current.append((index, unit))
        size += cost

    if current:
        batches.append(current)

    return batches


def extract_batch(client, request, batch):

    if not 1 <= len(batch) <= 4:
        raise ValueError("Invalid batch size")

    if any(
        not eligible(request, unit)
        for _, unit in batch
    ):
        raise ValueError("Ineligible batch unit")

    source = {"records": []}
    by_id = {}

    for index, unit in batch:

        record_id = f"r{index}"
        by_id[record_id] = unit

        source["records"].append({
            "record_id": record_id,
            "document_type": request.document_type,
            "record_type": unit.part.kind,
            "continued": False,
            "headers": [
                request.text[a:b]
                for a, b in header_key(unit)
            ],
            "segments": [
                request.text[a:b]
                for a, b in unit.ranges
            ],
        })

    instruction = (
        EXTRACTION_PROMPT.replace(
            "Верните только JSON с массивами mentions и facts.",
            "Для каждой записи сформируйте массивы mentions и facts."
        )
        + "\n"
        + NEWSPAPER_PROMPT
        + NEWSPAPER_EXTENSION
        + """

Обрабатывай записи records независимо.

Верни один JSON-объект с массивом records.
Для каждой входной записи верни record_id,
mentions и facts.

Сохраняй исходный record_id.
Не пропускай записи, даже если людей нет.

Не переноси людей, даты, факты, цитаты
и родственные отношения между записями.

Идентификаторы людей m1, m2 и далее
являются локальными внутри каждой записи.

Цитаты проверяются только внутри segments
соответствующей записи.
"""
    )

    response = client.complete(
        instruction, source, BatchResult
    )

    ids = [r.record_id for r in response.records]

    if (
        len(ids) != len(by_id)
        or set(ids) != set(by_id)
    ):
        raise ValueError(
            "Missing, duplicate or unknown record IDs"
        )

    results = {}

    for record in response.records:

        grounded = project(
            request,
            by_id[record.record_id],
            ExtractedRecord(
                mentions=record.mentions,
                facts=record.facts,
            ),
        )

        results[record.record_id] = grounded

    return results
