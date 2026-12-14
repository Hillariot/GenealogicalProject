"""Experimental batching with independent evidence scopes."""

from pydantic import BaseModel, ConfigDict, Field

from genealogy_extraction.hybrid.hybrid_extractor import NEWSPAPER_EXTENSION
from genealogy_extraction.qwen_extraction import (
    EXTRACTION_PROMPT,
    NEWSPAPER_PROMPT,
    ExtractedRecord,
    project,
)


class BatchRecord(ExtractedRecord):
    record_id: str


class BatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    records: list[BatchRecord] = Field(min_length=1, max_length=4)


def header_key(unit):
    if not unit.part:
        return ()

    return tuple((h.start, h.end) for h in unit.part.headers)


def ocr_scope(request, unit):
    """Return a trusted native block for a complete OCR line."""

    if not unit.part or unit.part.headers:
        return None

    if len(unit.ranges) != 1 or len(unit.part.lines) != 1:
        return None

    line = unit.part.lines[0]
    fragment = line.fragment

    if (
        fragment is None
        or fragment.kind != "line"
        or fragment.review_status is not None
        or fragment.role is not None
        or not line.block
        or fragment.parent_id != line.block
        or not fragment.bbox
        or unit.ranges[0] != (line.start, line.end)
    ):
        return None

    blocks = [
        item
        for item in request.fragments
        if item.kind == "block" and item.fragment_id == line.block
    ]

    if len(blocks) != 1:
        return None

    block = blocks[0]

    if block.review_status is not None or block.role is not None or not block.bbox:
        return None

    x1, y1, x2, y2 = fragment.bbox
    bx1, by1, bx2, by2 = block.bbox

    if not (bx1 <= x1 < x2 <= bx2 and by1 <= y1 < y2 <= by2):
        return None

    return line.block


def eligible(request, unit):
    if not (
        request.document_type == "newspaper"
        and not unit.review_only
        and unit.part is not None
        and not (unit.part.issues - {"ocr_record_candidate"})
        and not unit.part.continued
    ):
        return False

    if request.structure is not None:
        return getattr(unit, "batch_scope", None) is not None

    if request.fragments:
        return ocr_scope(request, unit) is not None

    return True


def batch_scope(request, unit):
    return (
        header_key(unit),
        getattr(unit, "batch_scope", None)
        if request.structure is not None
        else ocr_scope(request, unit)
        if request.fragments
        else None,
    )


def unit_size(unit):
    return sum(b - a for a, b in unit.ranges) + sum(b - a for a, b in header_key(unit))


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

        if not eligible(request, unit) or cost > max_chars:
            if current:
                batches.append(current)
                current = []
                size = 0

            batches.append([(index, unit)])
            continue

        incompatible = current and batch_scope(request, current[-1][1]) != batch_scope(
            request, unit
        )

        if current and (incompatible or len(current) >= max_records or size + cost > max_chars):
            batches.append(current)
            current = []
            size = 0

        current.append((index, unit))
        size += cost

    if current:
        batches.append(current)

    return batches


def omitted_all_people(request, unit, projection):
    from genealogy_extraction.reviewer import select_review

    return not projection.mentions and any(
        f.code == "missing_person" for f in select_review(request, unit, projection)
    )


def extract_batch(client, request, batch):

    if not 1 <= len(batch) <= 4:
        raise ValueError("Invalid batch size")

    if any(not eligible(request, unit) for _, unit in batch):
        raise ValueError("Ineligible batch unit")

    if len({batch_scope(request, unit) for _, unit in batch}) != 1:
        raise ValueError("Incompatible batch scopes")

    source = {"records": []}
    by_id = {}

    for index, unit in batch:
        record_id = f"r{index}"
        by_id[record_id] = unit

        source["records"].append(
            {
                "record_id": record_id,
                "document_type": request.document_type,
                "record_type": unit.part.kind,
                "continued": False,
                "headers": [request.text[a:b] for a, b in header_key(unit)],
                "segments": [request.text[a:b] for a, b in unit.ranges],
            }
        )
        if hint := getattr(unit, "structure_hint", None):
            source["records"][-1]["structure"] = hint

    instruction = (
        EXTRACTION_PROMPT.replace(
            "Верните только JSON с массивами mentions и facts.",
            "Для каждой записи сформируйте массивы mentions и facts.",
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

    response = client.complete(instruction, source, BatchResult)

    ids = [r.record_id for r in response.records]

    if len(ids) != len(by_id) or set(ids) != set(by_id):
        raise ValueError("Missing, duplicate or unknown record IDs")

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

    # JSON validity alone is insufficient: every record must pass its own proof.
    from genealogy_extraction.hybrid.hybrid_reuse import HybridReuseSession

    if isinstance(client, HybridReuseSession):
        client.accept(
            not any(
                result.issues or omitted_all_people(request, by_id[rid], result)
                for rid, result in results.items()
            )
        )

    return results
