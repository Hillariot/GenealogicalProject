import json
from pathlib import Path

import httpx
import pytest
from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import (
    QwenClient,
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenSettings,
    QwenUnavailable,
)
from genealogy_extraction.qwen_extraction import ExtractedRecord, QwenExtractor
from genealogy_extraction.qwen_matching import Assessment, assess_pair_baseline
from genealogy_extraction.records import link_continuations
from genealogy_ocr.result import OCRFragment
from jsonschema import Draft202012Validator

GOLD = json.loads(
    (Path(__file__).parents[1] / "experiment/kozlovka-gold.json").read_text(encoding="utf-8")
)


def client(reply, *, tokens=30, **settings):
    calls = []

    def mock(request):
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "rendered"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": list(range(tokens))})
        if isinstance(reply, int):
            return httpx.Response(reply)
        if reply is None:
            raise httpx.ReadTimeout("test-only")
        output = reply(body) if callable(reply) else reply
        if isinstance(output, httpx.Response):
            return output
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(output, ensure_ascii=False)
                            if isinstance(output, dict)
                            else output
                        },
                    }
                ]
            },
        )

    instance = QwenClient(
        QwenSettings(url="http://qwen.invalid:8080/v1", **settings),
        transport=httpx.MockTransport(mock),
    )
    return instance, calls


def source(text, kind="metric_book", *, page=1, fragments=()):
    return ExtractionRequest(
        document_id="doc",
        source_id="archive",
        page_id=f"page-{page}",
        input_version_id=f"source-{page}",
        page_number=page,
        document_type=kind,
        text=text,
        fragments=list(fragments),
    )


def test_kozlovka_whole_marriage_and_exact_historical_evidence():
    case = next(c for c in GOLD["cases"] if c["id"] == "marriage-73")
    groom = "Iона Сергѣевъ Дюжинькинъ"
    bride = "Параскева Егорова Чичинкина"
    guarantor = "Гавріилъ Ивановъ Дюжинькинъ"
    quote = "Поручители по женихѣ казенные крестьяне: села Казловки " + guarantor
    reply = {
        "mentions": [
            {"id": f"p{i}", "name": name, "quote": name}
            for i, name in enumerate((groom, bride, guarantor))
        ],
        "facts": [
            {
                "subject": "p0",
                "predicate": "marriage_date",
                "value": "16 января 1877 г.",
                "quote": "16 января 1877 г. брак",
                "related": None,
            },
            {
                "subject": "p0",
                "predicate": "guarantor",
                "value": guarantor,
                "quote": quote,
                "related": "p2",
            },
        ],
    }
    runtime, calls = client(reply)
    req = source(case["text"])
    result = QwenExtractor(runtime).extract(req)
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result
    assert [mention.original_text for mention in result.mentions] == [groom, bride, guarantor]
    assert result.facts[0].value.original == "16 января 1877 г."
    fact = result.facts[1]
    assert fact.status == "proposed" and fact.source_refs[0].quote == quote
    assert fact.depends_on_ids == [
        req.input_version_id,
        result.mentions[0].id,
        result.mentions[2].id,
    ]
    inference = calls[-1][1]
    assert json.loads(inference["messages"][1]["content"].removesuffix("\n/no_think"))[
        "segments"
    ] == [case["text"]]
    schema = inference["response_format"]["schema"]
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(reply)


def test_revision_groups_are_whole_and_separate():
    text = "Двор №1\nГлава Ивановъ\nЖена Марія\nДвор №2\nГлава Сидоровъ\nСынъ Петръ"
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source(text, "revision_list"))
    assert [record.label for record in result.records] == ["1", "2"]
    inputs = [str(payload) for payload in initial_prompts(calls)]
    assert len(inputs) == 2
    assert len(prompts(calls)) == 4  # Empty extraction omitted explicit household members.
    assert "Марія" in inputs[0] and "Сидоровъ" not in inputs[0]
    assert "Сидоровъ" in inputs[1] and "Марія" not in inputs[1]


@pytest.mark.parametrize(
    "reply",
    [
        "{",
        {"mentions": [], "facts": [], "extra": True},
        {
            "mentions": [{"id": "p", "name": "Мария", "quote": "Мария"}],
            "facts": [],
        },
    ],
)
def test_invalid_json_schema_or_fabricated_quote_is_rejected(reply):
    runtime, _ = client(reply, json_mode="off")
    with pytest.raises(QwenInvalidOutput):
        QwenExtractor(runtime).extract(source("Запись №1. Рождение\nВъ записи указана Марія"))


@pytest.mark.parametrize("reply", [503, None])
def test_unavailable_inference_uses_bounded_retries(reply):
    runtime, calls = client(reply, retries=1)
    with pytest.raises(QwenUnavailable):
        QwenExtractor(runtime).extract(source("Запись №1. Рождение\nМарія"))
    # A completed transient HTTP rejection may be retried; a silent read timeout
    # does not prove that the server stopped the first generation.
    assert [path for path, _ in calls].count("/v1/chat/completions") == (1 if reply is None else 2)


def test_large_record_stops_before_inference():
    runtime, calls = client({}, tokens=600, context_tokens=512, max_tokens=128)
    with pytest.raises(QwenContextExceeded):
        QwenExtractor(runtime).extract(source("Дворъ №1\nВся семья"))
    assert [path for path, _ in calls] == ["/apply-template", "/tokenize"]


@pytest.mark.parametrize("decision", ["same_person", "different_person", "uncertain"])
def test_assessment_schema_resolves_citations_from_the_pair(decision):
    pair = {"left_id": "l", "right_id": "r", "reason": "Проверка"}
    payload = {
        "decision": decision,
        "supporting": [pair] if decision == "same_person" else [],
        "conflicts": [pair] if decision == "different_person" else [],
    }
    runtime, calls = client(payload)
    left = {"evidence": {"l": {"source_refs": [{"quote": "Марія"}]}}}
    right = {"evidence": {"r": {"source_refs": [{"quote": "Мария"}]}}}
    result = assess_pair_baseline(runtime, left, right)
    assert result["decision"] == decision and result["status"] == "proposed"
    cited = result["supporting"] + result["conflicts"]
    if cited:
        assert cited[0]["left_sources"] == [{"quote": "Марія"}]
    if cited:
        with pytest.raises(QwenInvalidOutput):
            assess_pair_baseline(runtime, right, left)
    Draft202012Validator.check_schema(Assessment.model_json_schema())
    assert calls[-1][1]["response_format"]["schema"] != ExtractedRecord.model_json_schema()


def prompt_input(body):
    return json.loads(body["messages"][1]["content"].removesuffix("\n/no_think"))


def prompts(calls):
    return [prompt_input(body) for path, body in calls if path == "/v1/chat/completions"]


def initial_prompts(calls):
    """Segmentation assertions inspect the first pass; Reviewer scopes are tested separately."""
    return [
        prompt_input(body)
        for path, body in calls
        if path == "/v1/chat/completions"
        and "Дополнительная независимая проверка" not in body["messages"][0]["content"]
    ]


def reply_with_relatives(primary, relatives):
    mentions = [{"id": "person", "name": primary, "quote": primary}]
    facts = []
    for index, (predicate, name, quote) in enumerate(relatives):
        mid = f"relative-{index}"
        mentions.append({"id": mid, "name": name, "quote": name})
        facts.append(
            {
                "subject": "person",
                "related": mid,
                "predicate": predicate,
                "value": name,
                "quote": quote,
            }
        )
    return {"mentions": mentions, "facts": facts}


def test_two_births_with_same_child_name_and_multiple_godparents():
    first = (
        "28 июня 1879 г. родился Николай\n"
        "Отец: Пётръ Сидоровъ\n"
        "Крёстные: Семёнъ Васильевъ и Марія Игнатьева"
    )
    second = (
        "30 июня 1879 г. родился Николай\n"
        "Отец: Иванъ Кузьминъ\n"
        "Крёстные: Степанъ Дмитріевъ и Анна Егорова"
    )

    def model(body):
        (entry,) = prompt_input(body)["segments"]
        father, witnesses = (
            ("Пётръ Сидоровъ", ("Семёнъ Васильевъ", "Марія Игнатьева"))
            if entry == first
            else ("Иванъ Кузьминъ", ("Степанъ Дмитріевъ", "Анна Егорова"))
        )
        return reply_with_relatives(
            "Николай",
            [("father", father, "Отец: " + father)]
            + [("godparent", name, "Крёстные: " + " и ".join(witnesses)) for name in witnesses],
        )

    runtime, calls = client(model)
    req = source(first + "\r\n\r\n" + second, page=4)
    result = QwenExtractor(runtime).extract(req)
    assert [p["segments"] for p in initial_prompts(calls)] == [[first], [second]]
    assert [r.record_type for r in result.records] == ["birth", "birth"]
    assert len({m.id for m in result.mentions if m.original_text == "Николай"}) == 2
    assert [path for path, _ in calls] == [
        "/apply-template",
        "/tokenize",
        "/v1/chat/completions",
    ] * 4
    assert len(prompts(calls)) == 4  # The omitted birth dates select both records.
    for record, expected_father in zip(
        result.records, ("Пётръ Сидоровъ", "Иванъ Кузьминъ"), strict=True
    ):
        scoped = [f for f in result.facts if f.subject_id in record.mention_ids]
        assert len(scoped) == 3
        assert all(f.depends_on_ids[-1] in record.mention_ids for f in scoped)
        assert scoped[0].value.original == expected_father
        assert all(
            ref.page_id == "page-4" and ref.document_id == "doc"
            for f in scoped
            for ref in f.source_refs
        )
    rerun = QwenExtractor(runtime).extract(req)
    assert rerun.model_dump(exclude={"reviews", "diagnostics"}) == result.model_dump(
        exclude={"reviews", "diagnostics"}
    )
    assert rerun.diagnostics.review_calls == 0 and rerun.diagnostics.cache_hits == 2
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result


def test_two_marriages_same_date_and_similar_surnames_have_separate_guarantors():
    date = "16 января 1877 г. брак"
    entries = [
        f"{date}\nЖених: Иванъ Сидоровъ\nНевеста: Марія Попова\nПоручители по жениху: Пётръ Сидоровъ и Павелъ Поповъ",
        f"{date}\nЖених: Иванъ Сидоринъ\nНевеста: Марія Поповская\nПоручители по жениху: Пётръ Сидоринъ и Павелъ Поповскій",
    ]

    def model(body):
        (entry,) = prompt_input(body)["segments"]
        _, groom, bride, guarantors = entry.splitlines()
        people = guarantors.removeprefix("Поручители по жениху: ").split(" и ")
        return reply_with_relatives(
            groom.removeprefix("Жених: "),
            [("spouse", bride.removeprefix("Невеста: "), bride)]
            + [("guarantor", name, guarantors) for name in people],
        )

    runtime, calls = client(model)
    result = QwenExtractor(runtime).extract(source("\n".join(entries)))
    assert [p["segments"] for p in initial_prompts(calls)] == [[entry] for entry in entries]
    assert [r.record_type for r in result.records] == ["marriage", "marriage"]
    assert [f.value.original for f in result.facts if f.predicate == "spouse"] == [
        "Марія Попова",
        "Марія Поповская",
    ]
    assert sum(f.predicate == "guarantor" for f in result.facts) == 4

    invalid, _ = client(
        reply_with_relatives(
            "Иванъ Сидоровъ", [("spouse", "Марія Поповская", "Невеста: Марія Поповская")]
        )
    )
    partial = QwenExtractor(invalid).extract(source("\n".join(entries)))
    assert not partial.facts
    assert [mention.original_text for mention in partial.mentions] == [
        "Иванъ Сидоровъ",
        "Марія Поповская",
    ]
    assert [record.mention_ids for record in partial.records] == [
        [partial.mentions[0].id],
        [partial.mentions[1].id],
    ]
    assert all("qwen_unresolved_output" in record.issues for record in partial.records)


def test_revision_household_preserves_three_generations_in_one_request():
    family = (
        "Дворъ №5\n1. Глава двора: Иванъ Петровъ, 70 лѣтъ\n"
        "2. Его сынъ Семёнъ Ивановъ, 45 лѣтъ\n3. Сынъ Семёна Алексѣй Семёновъ, 20 лѣтъ\n"
        "4. Дочь Алексѣя Варвара, 2 лѣтъ"
    )
    next_family = "Дворъ №6\n1. Глава двора: Андрей Акимовъ"
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source(family + "\n" + next_family, "revision_list"))
    assert [p["segments"] for p in initial_prompts(calls)] == [[family], [next_family]]
    assert [(r.label, r.record_type) for r in result.records] == [
        ("5", "household"),
        ("6", "household"),
    ]
    assert not any(r.uncertain for r in result.records)


@pytest.mark.parametrize("page, linked", [(2, True), (3, False)])
def test_continuation_preserves_prior_page_reference_and_local_prompt(page, linked):
    first = "Запись №5. Рождение\nРодившийся: Николай\nПродолжение следует"
    second = (
        "Продолжение записи №5\nКрёстные: Анна и Семён\nЗапись №6. Рождение\nРодившийся: Григорий"
    )
    runtime, calls = client({"mentions": [], "facts": []})
    extractor = QwenExtractor(runtime)
    a, b = link_continuations(
        [
            extractor.extract(source(first)),
            extractor.extract(source(second, page=page)),
        ]
    )
    prior, continued, following = a.records[0], *b.records
    assert "continues_on_next_page" in prior.issues
    assert continued.continued and following.label == "6"
    assert [p["continued"] for p in initial_prompts(calls)] == [False, True, False]
    payloads = initial_prompts(calls)
    assert "Николай" not in str(payloads[1]) and "Григорий" not in str(payloads[1])
    assert "Крёстные: Анна и Семён" in str(payloads[1]["segments"])
    if linked:
        assert continued.id == prior.id
        assert continued.continuation_of.input_version_id == "source-1"
        assert continued.continuation_of.source_ref.page_id == "page-1"
        assert continued.continuation_of.source_ref.quote == "Запись №5. Рождение"
    else:
        assert continued.continuation_of is None
        assert "continuation_without_prior_page" in continued.issues


def test_duplicate_entry_number_on_previous_page_blocks_continuation():
    runtime, _ = client({"mentions": [], "facts": []})
    extractor = QwenExtractor(runtime)
    a = extractor.extract(source("Рождение\n1. Родившийся: Пётр\n1. Родившийся: Иван"))
    b = extractor.extract(source("Продолжение записи №1. Рождение\nКрёстные: Анна", page=2))
    a, b = link_continuations([a, b])
    assert len(a.records) == 2
    assert b.records[0].uncertain
    assert b.records[0].continuation_of is None
    assert "ambiguous_continuation_label" in b.records[0].issues


def test_ambiguous_predecessor_does_not_make_continuation_certain():
    runtime, _ = client({"mentions": [], "facts": []})
    extractor = QwenExtractor(runtime)
    a = extractor.extract(source("Запись №5. Брак\nЖених: Иван; Невеста: Анна; Жених: Пётр"))
    b = extractor.extract(source("Продолжение записи №5. Брак\nПоручитель Василій", page=2))
    a, b = link_continuations([a, b])
    assert "multiple_possible_records" in a.records[0].issues
    assert b.records[0].uncertain and b.records[0].continuation_of is None
    assert "continuation_boundary_unverified" in b.records[0].issues


def test_unassigned_prefix_and_review_required_start_do_not_expand_other_records():
    first = "Запись №2. Рождение\nРодившийся: Пётр"
    second = "Запись №4. Рождение\nРодившийся: Анна"
    prefix = "Продолжение предыдущей записи\nКрёстные: Фёдор"
    uncertain = "Запись №3. Рождение"
    text = "\n".join((prefix, first, uncertain + "\nРодившийся: Иван", second))
    review_fragment = OCRFragment(
        kind="line",
        text=uncertain,
        order=0,
        bbox=[0, 120, 200, 135],
        review_status="review_required",
    )
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source(text, fragments=[review_fragment]))
    assert [p["segments"] for p in initial_prompts(calls)] == [[first], [second]]
    assert [r.uncertain for r in result.records] == [True, False, True, False]
    assert "unresolved_continuation" in result.records[0].issues
    assert "unassigned_record_text" in result.records[2].issues
    assert result.records[2].marker.fragment == review_fragment
    assert any(
        ref.quote == uncertain + "\nРодившийся: Иван" for ref in result.records[2].source_refs
    )
    assert result.request.text == text


@pytest.mark.parametrize(
    "text, issue",
    [
        ("Крёстные: Анна\nПоручители: Василий", "no_reliable_record_boundary"),
        (
            "16 января 1877 г. брак; Жених: Иван; 16 января 1877 г. брак; Жених: Пётр",
            "multiple_possible_records",
        ),
        (
            "Запись №5. Брак\nЖених: Иван; Невеста: Мария; Жених: Пётр; Невеста: Анна",
            "multiple_possible_records",
        ),
    ],
)
def test_ambiguous_page_or_inline_boundary_is_retained_without_model_inference(text, issue):
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source(text))
    (record,) = result.records
    assert record.uncertain and issue in record.issues
    assert not initial_prompts(calls) and not result.mentions and not result.facts
    if issue == "no_reliable_record_boundary":
        assert [p["segments"] for p in prompts(calls)] == [[line] for line in text.splitlines()]
        assert len(result.reviews) == 2
    else:
        assert not calls
    assert any(ref.quote == text for ref in record.source_refs)
    assert all(
        ref.quote == text[span.start : span.end]
        for span, ref in zip(record.evidence, record.source_refs, strict=True)
    )


def test_standalone_date_after_paragraph_break_does_not_extend_prior_birth():
    first = "28 июня 1879 г. родилась Анна\nОтец: Пётр"
    ambiguous = "29 июня 1879 г.\nРодители: Иван и Марія"
    last = "1 июля 1879 г. родился Николай"
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source("\n\n".join((first, ambiguous, last))))
    assert [p["segments"] for p in initial_prompts(calls)] == [[first], [last]]
    assert "unassigned_record_text" in result.records[1].issues
    assert any(ref.quote == ambiguous for ref in result.records[1].source_refs)


def native_columns(*columns, parented=True, shift=0, interleaved=False):
    fragments = []
    order = 0
    for block, text in enumerate(columns):
        parent = f"block-1-{block + 1}"
        if parented:
            fragments.append(OCRFragment(kind="block", fragment_id=parent, text=text, order=block))
        for row, line in enumerate(text.splitlines()):
            y = row * 25 + block * shift
            x = block * 200
            fragments.append(
                OCRFragment(
                    kind="line",
                    fragment_id=f"line-1-{block + 1}-{row + 1}",
                    text=line,
                    parent_id=parent if parented else None,
                    order=order,
                    bbox=[x, y, x + 180, y + 20],
                )
            )
            order += 1
    if interleaved:
        reading_order = sorted(
            (fragment for fragment in fragments if fragment.kind == "line"),
            key=lambda fragment: (fragment.bbox[1], fragment.bbox[0]),
        )
        for index, fragment in enumerate(reading_order):
            fragment.order = index
        return source("\n".join(fragment.text for fragment in reading_order), fragments=fragments)
    return source("\n".join(columns), fragments=fragments)


@pytest.mark.parametrize("interleaved", [False, True])
def test_native_columns_join_only_same_entry_and_preserve_cell_geometry(interleaved):
    req = native_columns(
        "Рождение\nРодившийся\n1. Иванъ\n2. Пётръ",
        "Рождение\nОтец\n1. Семёнъ\n2. Василій",
        interleaved=interleaved,
    )

    def model(body):
        child, father = (value[3:] for value in prompt_input(body)["segments"])
        return reply_with_relatives(
            child, [("father", father, "1. " + father if child == "Иванъ" else "2. " + father)]
        )

    runtime, calls = client(model)
    result = QwenExtractor(runtime).extract(req)
    assert [p["segments"] for p in prompts(calls)] == [
        ["1. Иванъ", "1. Семёнъ"],
        ["2. Пётръ", "2. Василій"],
    ]
    assert [f.value.original for f in result.facts] == ["Семёнъ", "Василій"]
    assert all(set(r.column_roles.values()) == {"child", "father"} for r in result.records)
    for record in result.records:
        assert record.marker.fragment.bbox
        assert {e.fragment.parent_id for e in record.evidence if e.fragment} == {
            "block-1-1",
            "block-1-2",
        }
    assert len(result.locations) == 4


def test_same_number_without_row_alignment_does_not_join_columns():
    req = native_columns("Рождение\nРодившийся\n1. Иванъ", "Рождение\nОтец\n1. Семёнъ", shift=100)
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(req)
    assert [p["segments"] for p in prompts(calls)] == [["1. Иванъ"], ["1. Семёнъ"]]
    assert len(result.records) == 2
    assert all("unverified_column_alignment" in r.issues for r in result.records)


def test_interleaved_geometry_without_parent_blocks_is_not_sent_to_qwen():
    req = native_columns(
        "Запись №1. Рождение\nРодившийся: Иванъ",
        "Запись №2. Рождение\nРодившийся: Пётръ",
        parented=False,
    )
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(req)
    assert not calls
    assert len(result.records) == 2
    assert all("ambiguous_ocr_layout" in r.issues for r in result.records)
    assert all(r.marker.fragment.bbox for r in result.records)


def test_death_entry_from_kozlovka_and_numbered_entry_keep_their_own_text():
    first = next(case["text"] for case in GOLD["cases"] if case["id"] == "death-687")
    second = "№2 17 января 1911 г. умерла Марія Андреева Болтунова 61 год"
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source(first + "\n" + second))
    assert [p["segments"] for p in initial_prompts(calls)] == [[first], [second]]
    assert [r.record_type for r in result.records] == ["death", "death"]
    assert result.records[1].label == "2"


def test_bare_marker_of_another_event_does_not_absorb_dated_birth():
    marker = "Запись №2. Брак"
    birth = "27-го 1884 г. родился Василій"
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source(marker + "\n" + birth))
    assert [p["segments"] for p in initial_prompts(calls)] == [[marker], [birth]]
    assert [record.record_type for record in result.records] == ["marriage", "birth"]


def test_numeric_ages_join_only_with_explicit_rows_of_same_revision_household():
    req = native_columns(
        "Мужеский пол\nДвор №5\n1. Иванъ\n2. Семёнъ",
        "Возраст мужчин ныне (лет)\nДвор №5\n1:70\n2:45",
    ).model_copy(update={"document_type": "revision_list"})
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(req)
    assert [p["segments"] for p in prompts(calls)] == [
        ["Двор №5\n1. Иванъ\n2. Семёнъ", "Двор №5\n1:70\n2:45"],
    ]
    assert len(result.records) == 1 and not result.records[0].uncertain

    bad = native_columns(
        "Мужеский пол\nДвор №5\n1. Иванъ\n2. Семёнъ",
        "Возраст мужчин ныне (лет)\nДвор №5\n45\n70",
    ).model_copy(update={"document_type": "revision_list"})
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(bad)
    assert [p["segments"] for p in prompts(calls)] == [["Двор №5\n1. Иванъ\n2. Семёнъ"]]
    assert "column_without_participants" in result.records[1].issues
    assert any("45\n70" in ref.quote for ref in result.records[1].source_refs)


def test_saved_revision_ocr_without_household_boundaries_keeps_text_and_geometry():
    fixture = (
        Path(__file__).parents[2]
        / "recognition/pilots/ocr-06/results/ocr06-te-37-2-193-part12-p21.json"
    )
    saved = json.loads(fixture.read_text(encoding="utf-8"))
    fragments = [
        OCRFragment(
            kind="line",
            fragment_id=region["region_id"],
            text=region["recognized_text"],
            order=region["reading_order"],
            bbox=region["bbox"],
        )
        for region in saved["regions"]
    ]
    req = source(saved["recognized_text"], "revision_list", page=21, fragments=fragments)
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(req)
    assert not calls and result.request == req
    (record,) = result.records
    assert record.uncertain and "no_reliable_record_boundary" in record.issues
    assert any(
        ref.quote == req.text.strip() and ref.page_id == "page-21" for ref in record.source_refs
    )
    assert any(e.fragment and e.fragment.bbox for e in record.evidence)


def test_short_newspaper_note_without_coordinates_keeps_native_order():
    text = "Архивная заметка\nПечатное объявление"
    runtime, calls = client({"mentions": [], "facts": []})
    result = QwenExtractor(runtime).extract(source(text, "newspaper"))
    assert [p["segments"] for p in prompts(calls)] == [[text]]
    (record,) = result.records
    assert any(reference.quote == text for reference in record.source_refs)


NAMES = (
    "Иван Иванович Иванов",
    "Мария Петровна Никитина",
    "Сергей Львович Воронов",
    "Анна Семёновна Волкова",
    "Егор Дмитриевич Корнев",
    "Николай Григорьевич Соколов",
    "Пётр Николаевич Ларин",
    "Евдокия Павловна Фролова",
    "Василий Захарович Орлов",
    "Елизавета Фёдоровна Уварова",
)


def list_reply(body):
    mentions, facts = [], []
    for index, segment in enumerate(prompt_input(body)["segments"]):
        begin = segment.partition(". ")[2] if segment[0].isdigit() else segment
        name = begin.rstrip(",;")
        key = str(index)
        surname = name.split()[-1]
        mentions.append({"id": key, "name": name, "quote": name})
        facts.append(
            {
                "subject": key,
                "predicate": "surname",
                "value": surname,
                "quote": name,
                "related": None,
            }
        )
    return {"mentions": mentions, "facts": facts}


def test_newspaper_list_batches_keep_wrapped_names_and_verbatim_evidence():
    heading = "ДЕПУТАТЫ СЕЛЬСКОГО СОВЕТА"
    wrapped = NAMES[3].replace(" ", "\n", 1)
    text = heading + "\n\n" + ", ".join(NAMES[:3]) + ";\n" + "\n".join((wrapped, *NAMES[4:]))
    req = source(text, "newspaper")
    runtime, calls = client(list_reply)
    result = QwenExtractor(runtime).extract(req)
    batches = prompts(calls)
    assert [len(batch["segments"]) for batch in batches] == [4, 4, 2]
    assert all(batch["headers"] == [heading] for batch in batches)
    assert batches[0]["segments"][-1] == wrapped
    assert [mention.original_text for mention in result.mentions] == [
        *NAMES[:3],
        wrapped,
        *NAMES[4:],
    ]
    assert len({mention.id for mention in result.mentions}) == len(NAMES) == len(result.facts)
    assert all(fact.depends_on_ids[0] == req.input_version_id for fact in result.facts)
    for span, entity in zip(result.spans, [*result.mentions, *result.facts], strict=True):
        assert entity.source_refs[0].quote == text[span.start : span.end]
    assert all(heading in {ref.quote for ref in record.source_refs} for record in result.records)
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result


def test_newspaper_list_with_inline_heading_and_descriptions_keeps_small_batches():
    heading = "Список избранных:"
    entries = [name + ", житель села" for name in NAMES[:8]]
    text = heading + " " + ";\n".join("; ".join(entries[i : i + 2]) for i in range(0, 8, 2))
    runtime, calls = client({"mentions": [], "facts": []})
    QwenExtractor(runtime).extract(source(text, "newspaper"))
    assert [p["segments"] for p in initial_prompts(calls)] == [
        [entry + ";" for entry in entries[:4]],
        [*(entry + ";" for entry in entries[4:7]), entries[7]],
    ]
    assert all(p["headers"] == [heading] for p in initial_prompts(calls))


def test_newspaper_scopes_headings_to_columns_and_withholds_detached_text():
    heading = "ДЕПУТАТЫ СЕЛЬСКИХ СОВЕТОВ"
    left, right = "В Первом сельсовете:", "Во Втором сельсовете:"
    other = "Екатерина Егоровна Назарова"
    req = native_columns(
        heading, "\n".join((left, *NAMES[:5])), "\n".join((right, *NAMES[5:])), other
    ).model_copy(update={"document_type": "newspaper"})
    for fragment in req.fragments:
        if fragment.text == heading:
            fragment.bbox = (0, 0, 600, 20)
            fragment.role = "heading_candidate"
        elif fragment.bbox:
            x0, y0, x1, y1 = fragment.bbox
            fragment.bbox = (x0, y0 + 25, x1, y1 + 25)
        if fragment.text == other:
            fragment.review_status = "review_required"

    runtime, calls = client(list_reply)
    result = QwenExtractor(runtime).extract(req)
    assert [p["segments"] for p in prompts(calls)] == [
        list(NAMES[:4]),
        [NAMES[4]],
        list(NAMES[5:9]),
        [NAMES[9]],
    ]
    assert [p["headers"] for p in prompts(calls)] == [
        [heading, left],
        [heading, left],
        [heading, right],
        [heading, right],
    ]
    assert [m.original_text for m in result.mentions] == list(NAMES)
    location = next(loc for loc in result.locations if loc.entity_id == result.mentions[0].id)
    assert location.fragment.text == NAMES[0] and location.fragment.bbox == (200, 50, 380, 70)
    assert all(record.evidence and not record.uncertain for record in result.records[:-1])
    assert any(e.fragment and e.fragment.text == heading for e in result.records[3].evidence)
    detached = result.records[-1]
    assert detached.issues == ["newspaper_ocr_review_required"] and not detached.mention_ids
    assert detached.marker.fragment.bbox == (600, 25, 780, 45)


def test_newspaper_partial_responses_keep_verified_memos_and_deduplicate_repair():
    text = "\n".join((*NAMES, NAMES[0]))
    calls_by_entry = {}

    def reply(body):
        value = prompt_input(body)["segments"][0]
        calls_by_entry[value] = calls_by_entry.get(value, 0) + 1
        attempt = calls_by_entry[value]
        if value == NAMES[4]:
            return "неполный JSON"
        response = list_reply(body)
        if value == NAMES[0] and attempt == 1:
            response["facts"].append({**response["facts"][0], "quote": "Иванов"})
            response["facts"].append(
                {
                    "subject": "0",
                    "predicate": "occupation",
                    "value": "кузнец",
                    "quote": "несуществующая цитата",
                    "related": None,
                }
            )
        if value == NAMES[0] and attempt == 2:
            response["facts"][0]["quote"] = "Иванов"
        return response

    runtime, _ = client(reply)
    result = QwenExtractor(runtime).extract(source(text, "newspaper"))
    assert [m.original_text for m in result.mentions] == [*NAMES[:4], *NAMES[8:], NAMES[0]]
    assert len(result.facts) == len(result.mentions) == 7
    assert result.mentions[0].id != result.mentions[-1].id
    assert result.records[1].issues == ["qwen_unresolved_output"]
    assert any("Дословная цитата отсутствует" in note for note in result.limitations)
    assert any("полным корректным JSON" in note for note in result.limitations)


def test_newspaper_generation_limit_retries_smaller_batches_and_keeps_other_results():
    text = "\n".join(NAMES[:5])

    def reply(body):
        segments = prompt_input(body)["segments"]
        if len(segments) > 2 or segments == [NAMES[4]]:
            return httpx.Response(200, json={"choices": [{"finish_reason": "length"}]})
        return list_reply(body)

    runtime, calls = client(reply, max_tokens=1536)
    result = QwenExtractor(runtime).extract(source(text, "newspaper"))
    assert [p["segments"] for p in prompts(calls)] == [
        list(NAMES[:4]),
        list(NAMES[:2]),
        list(NAMES[2:4]),
        [NAMES[4]],
    ]
    assert [m.original_text for m in result.mentions] == list(NAMES[:4])
    assert all(body["max_tokens"] == 1536 for path, body in calls if path.endswith("completions"))
    assert result.records[-1].issues == ["qwen_generation_limit"]
    assert any("1536 токенов" in note and "Пакет разделён" in note for note in result.limitations)


def test_newspaper_notes_and_independent_http_error():
    first = "В газете напечатали обращение Ивана Соколова."
    second = "Письмо подписала Анна Фёдорова."
    text = "ЗАМЕТКА\n" + first + "\n\nПИСЬМО\n" + second

    def reply(body):
        if prompt_input(body)["segments"] == [first]:
            return httpx.Response(400)
        name = "Анна Фёдорова"
        return {"mentions": [{"id": "p1", "name": name, "quote": name}], "facts": []}

    runtime, calls = client(reply)
    result = QwenExtractor(runtime).extract(source(text, "newspaper"))
    assert [p["segments"] for p in initial_prompts(calls)] == [[first], [second]]
    assert [p["headers"] for p in initial_prompts(calls)] == [["ЗАМЕТКА"], ["ПИСЬМО"]]
    assert [mention.original_text for mention in result.mentions] == ["Анна Фёдорова"]
    assert "qwen_unresolved_output" in result.records[0].issues


def test_newspaper_ambiguous_interleaved_layout_uses_independent_source_lines():
    request = native_columns(
        "\n".join(NAMES[:3]), "\n".join(NAMES[3:6]), parented=False, interleaved=True
    ).model_copy(update={"document_type": "newspaper"})
    runtime, calls = client(list_reply)
    result = QwenExtractor(runtime).extract(request)
    assert [p["segments"] for p in prompts(calls)] == [[line] for line in request.text.splitlines()]
    assert all(record.issues == ["ambiguous_newspaper_layout"] for record in result.records)
    assert result.request.text == request.text
