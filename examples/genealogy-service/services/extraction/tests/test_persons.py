"""Real bundled Natasha inference on synthetic text; no control-set accuracy claim."""

import json
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path

import pytest
from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_matching.adapters import from_extraction
from genealogy_ocr.result import OCRDocumentResult, OCRPageResult
from jsonschema import Draft202012Validator
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]


def person_extractor():
    from genealogy_extraction import person_extractor as legacy_extractor

    return legacy_extractor()


pytestmark = pytest.mark.skipif(
    find_spec("natasha") is None, reason="Install the optional legacy extraction extra"
)


def request(text, **kwargs):
    return ExtractionRequest(
        document_id="doc-1",
        page_id="page-1",
        source_id="source-1",
        input_version_id="version-1",
        text=text,
        **kwargs,
    )


def extract(text, **kwargs):
    return person_extractor().extract(request(text, **kwargs))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "В газете сообщили об Иване Петровиче Сидорове и Марии Ивановой.",
            ["Иване Петровиче Сидорове", "Марии Ивановой"],
        ),
        (
            "У крестьянина Ивана Петрова и жены его Анны родился сын Николай.",
            ["Ивана Петрова", "Анны", "Николай"],
        ),
        (
            "По ревизии: Петровъ Иванъ Ивановичъ 40 лѣтъ; жена его Марья 35 лѣтъ; сынъ Алексѣй 10 лѣтъ.",
            ["Петровъ Иванъ Ивановичъ", "Марья", "Алексѣй"],
        ),
        ("Иван Петрович передал письмо Ивану Петровичу.", ["Иван Петрович", "Ивану Петровичу"]),
        ("Купец Петров прибыл. Отец Иванович. Вдова Анна.", ["Петров", "Иванович", "Анна"]),
        (
            "Иван Иванович Сидоров, Петр Петрович Смирнов и Анна Кузнецова.",
            ["Иван Иванович Сидоров", "Петр Петрович Смирнов", "Анна Кузнецова"],
        ),
        ("Крестьянинъ Ѳедоръ Ивановичъ Петровъ.", ["Ѳедоръ Ивановичъ Петровъ"]),
        ("Петров Иван", ["Петров Иван"]),
        ("Встретили Ивановича и Петрова.", ["Ивановича", "Петрова"]),
        ("Иванов и Петров пришли.", ["Иванов", "Петров"]),
        ("Фамилия: Иванов. Имя: Иван. Отчество: Иванович.", ["Иванов", "Иван", "Иванович"]),
    ],
)
def test_document_genres_partial_names_and_exact_evidence(text, expected):
    result = extract(text)
    assert [m.original_text for m in result.mentions] == expected
    assert all(m.person_id is None for m in result.mentions)
    assert all(m.name.original == m.name.value == m.original_text for m in result.mentions)
    assert all(0 < m.confidence < 1 for m in result.mentions)
    spans = {s.entity_id: s for s in result.spans}
    schema = json.loads((ROOT / "contracts/PersonMention.json").read_text(encoding="utf-8"))[
        "output_schema"
    ]
    for mention in result.mentions:
        Draft202012Validator(schema).validate(mention.model_dump(mode="json"))
        span = spans[mention.id]
        assert text[span.start : span.end] == mention.original_text
        ref = mention.source_refs[0]
        assert ref.quote == mention.original_text
        assert (ref.document_id, ref.page_id, ref.source_id) == ("doc-1", "page-1", "source-1")
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result
    assert len(from_extraction(result).mentions) == len(expected)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "неразборчиво",
        "Ѣѣ і ъ",
        "В Государственном Архиве имеется запись о неизвестном",
        "Вера в победу. Газета «Надежда» вышла в Туле.",
    ],
)
def test_non_persons_and_unknown_values_do_not_invent_people(text):
    result = extract(text)
    assert not result.mentions and not result.facts


def test_repeated_mentions_are_distinct_and_reruns_are_stable():
    text = "Иван Петрович Сидоров\nИван Петрович Сидоров"
    result = extract(text)
    assert len(result.mentions) == 2
    assert len({m.id for m in result.mentions}) == 2
    assert all(m.person_id is None for m in result.mentions)
    assert result == extract(text)
    changed = person_extractor().extract(
        request(text).model_copy(update={"input_version_id": "v2"})
    )
    assert {m.id for m in result.mentions}.isdisjoint(m.id for m in changed.mentions)


def page(page_id, number, text, kind="newspaper", status="completed", **kwargs):
    return OCRPageResult(
        page_id=page_id,
        page_number=number,
        document_type=kind,
        image_id=f"image-{number}",
        image_sha256="a" * 64,
        recognized_text=text,
        provider="tesseract",
        status=status,
        errors=[] if status == "completed" else [{"code": "test", "message": "fixture"}],
        **kwargs,
    )


def test_multi_page_mixed_document_partial_and_failed_pages():
    document = OCRDocumentResult(
        document_id="doc-1",
        document_type="mixed",
        status="partial",
        pages=[
            page("page-1", 1, "Иван Петрович Сидоров"),
            page("page-2", 2, "Иван Петрович Сидоров", "metric_book", "partial"),
            page("page-3", 3, None, "revision_list", "failed"),
        ],
    )
    results = person_extractor().extract_document(
        document, source_id="source-1", input_version_ids={"page-1": "v1", "page-2": "v2"}
    )
    assert [r.request.page_id for r in results] == ["page-1", "page-2"]
    assert results[0].mentions[0].id != results[1].mentions[0].id
    assert [r.mentions[0].source_refs[0].page_id for r in results] == ["page-1", "page-2"]


def test_geometry_retains_original_fragment_boxes_without_changing_shared_contract():
    text = "Об Иване Петровиче Сидорове сообщили в газете."
    fragments = [
        dict(
            kind="word",
            order=i,
            text=word,
            fragment_id=f"w-{i}",
            bbox=[10 + i * 30, 20, 38 + i * 30, 40],
        )
        for i, word in enumerate(text.split())
    ]
    result = extract(text, fragments=fragments)
    assert [loc.fragment.text for loc in result.locations] == ["Иване", "Петровиче", "Сидорове"]
    assert all(loc.entity_id == result.mentions[0].id for loc in result.locations)
    assert [loc.fragment.bbox for loc in result.locations] == [
        (40, 20, 68, 40),
        (70, 20, 98, 40),
        (100, 20, 128, 40),
    ]
    assert len(from_extraction(result).mentions) == 1


def test_repeated_lines_geometry_is_bound_by_sequence_not_first_text_match():
    text = "Иван Петрович Сидоров\nИван Петрович Сидоров"
    fragments = [
        dict(kind="line", order=i, text=line, bbox=[0, i * 20, 100, i * 20 + 10])
        for i, line in enumerate(text.splitlines())
    ]
    result = extract(text, fragments=fragments)
    assert [loc.entity_id for loc in result.locations] == [m.id for m in result.mentions]
    assert [loc.fragment.bbox for loc in result.locations] == [(0, 0, 100, 10), (0, 20, 100, 30)]
    assert not extract(text, fragments=fragments[:1]).locations


def test_missing_or_unaligned_geometry_stays_unknown():
    result = extract(
        "Купец Петров прибыл.",
        fragments=[dict(kind="line", order=0, text="Другая строка", bbox=[0, 0, 100, 10])],
    )
    assert not result.locations
    assert not extract("Купец Петров прибыл.").locations
    data = result.model_dump()
    data["locations"] = [
        {
            "entity_id": "missing",
            "fragment": data["request"]["fragments"][0],
            "text_start": 0,
            "text_end": 1,
        }
    ]
    with pytest.raises(ValidationError, match="Location must reference"):
        ExtractionResult.model_validate(data)


def test_facts_are_scoped_to_each_person_including_partial_names():
    result = extract("Петров Иван Петрович родился 1860; Анна умерла 1900")
    assert [m.original_text for m in result.mentions] == ["Петров Иван Петрович", "Анна"]
    dates = [f for f in result.facts if f.predicate.endswith("_date")]
    assert [f.predicate for f in dates] == ["birth_date", "death_date"]
    assert [f.value.value for f in dates] == ["1860", "1900"]
    assert [f.subject_id for f in dates] == [m.id for m in result.mentions]


def test_location_cannot_be_reassigned_to_another_person():
    result = extract(
        "Иван Петров, Анна Сидорова",
        fragments=[dict(kind="word", order=0, text="Иван", bbox=[0, 0, 10, 10])],
    )
    assert len(result.mentions) == 2 and len(result.locations) == 1
    data = result.model_dump()
    data["locations"][0]["entity_id"] = result.mentions[1].id
    with pytest.raises(ValidationError, match="Location text must overlap"):
        ExtractionResult.model_validate(data)


def test_shared_worker_instance_is_safe_for_concurrent_requests():
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(extract, ["Купец Петров прибыл.", "Вдова Анна умерла."] * 2))
    assert [[m.original_text for m in r.mentions] for r in results] == [
        ["Петров"],
        ["Анна"],
        ["Петров"],
        ["Анна"],
    ]
