"""NLP-01 selective review with fixed responses and a network-forbidden transport."""

import copy

import httpx
import pytest
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen_extraction import ExtractedRecord, QwenExtractor, project
from genealogy_extraction.reviewer import select_review
from genealogy_extraction.segmentation import RecordUnit
from genealogy_ocr.result import OCRFragment
from pydantic import ValidationError
from test_qwen import client, prompt_input, prompts, source
from test_qwen_quality import claim, mention


def run(text, first, second=None, *, kind="other", fragments=()):
    replies = iter([first, second if second is not None else first])
    runtime, calls = client(lambda _: next(replies), model="qwen3.8-27b")
    result = QwenExtractor(runtime).extract(source(text, kind, fragments=fragments))
    return result, calls


@pytest.mark.parametrize("date", ["1860", "около 1860 года", "1860–1862", "12 мая"])
def test_complete_source_dates_and_uncalibrated_half_confidence_do_not_trigger_review(date):
    name = "Іоаннъ Сергѣевичъ Козловъ"
    text = f"{name} родился {date}"
    output = {"mentions": [mention("p", name)], "facts": [claim("p", "birth_date", date, text)]}
    result, calls = run(text, output)
    assert len(prompts(calls)) == 1
    assert not result.reviews and "reviews" not in result.model_dump()
    assert result.mentions[0].original_text == name
    assert result.facts[0].value.original == date


def test_empty_first_pass_with_a_person_cue_accepts_verified_additions_as_proposed():
    text = "Иванъ Петровичъ Сидоровъ родился около 1860 года"
    second = {
        "mentions": [mention("p", "Иванъ Петровичъ Сидоровъ")],
        "facts": [claim("p", "birth_date", "1860", text)],
    }
    result, calls = run(text, {"mentions": [], "facts": []}, second)
    assert len(prompts(calls)) == 2
    assert len(result.mentions) == len(result.facts) == 1
    (review,) = result.reviews
    assert review.status == "completed" and "missing_person" in review.reasons
    assert len(review.mentions) == len(review.facts) == 1
    assert review.facts[0].value.precision == "approximate"
    assert review.facts[0].status == "proposed"
    assert all(f.assessment == "missing" for f in review.findings)
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result


def test_empty_event_with_single_given_name_is_also_selected():
    result, calls = run("Родился Иванъ", {"mentions": [], "facts": []})
    assert len(prompts(calls)) == 2
    assert result.reviews[0].reasons == ["missing_person"]


def test_irrelevant_empty_text_does_not_trigger_review():
    result, calls = run(
        "Сведения о погоде. Продажа сельскохозяйственных орудий.", {"mentions": [], "facts": []}
    )
    assert len(prompts(calls)) == 1 and not result.reviews


def test_false_person_institution_gets_a_doubt_without_deleting_the_initial_proposal():
    name = "Уездный Суд"
    result, calls = run(
        name, {"mentions": [mention("p", name)], "facts": []}, {"mentions": [], "facts": []}
    )
    assert len(prompts(calls)) == 2 and result.mentions[0].original_text == name
    (review,) = result.reviews
    assert "suspicious_person" in review.reasons
    assert any(
        f.code == "review_disagreement"
        and f.assessment == "doubtful"
        and f.entity_ids == [result.mentions[0].id]
        for f in review.findings
    )


@pytest.mark.parametrize(
    "predicate,value,suffix",
    [
        ("birth_date", "1860", "родился 1860"),
        ("death_date", "1900", "умер 1900"),
        ("birth_place", "селе Козловка", "место рождения: селе Козловка"),
        ("residence", "селе Козловка", "место жительства: селе Козловка"),
    ],
)
def test_missing_dates_places_and_events_use_existing_fact_schema(predicate, value, suffix):
    name = "Иванъ Петровичъ Сидоровъ"
    text = name + " " + suffix
    first = {"mentions": [mention("p", name)], "facts": []}
    second = {**first, "facts": [claim("p", predicate, value, text)]}
    result, calls = run(text, first, second)
    assert len(prompts(calls)) == 2
    assert "missing_information" in result.reviews[0].reasons
    assert result.facts[0].predicate == result.reviews[0].facts[0].predicate == predicate
    assert any(f.assessment == "confirmed" for f in result.reviews[0].findings)


def test_reviewer_does_not_accept_invented_names_dates_places_or_kinship():
    text = "Свидетель: И. Ивановъ; Поручитель: Пётръ"
    first = {"mentions": [mention("i", "И. Ивановъ"), mention("p", "Пётръ")], "facts": []}
    second = {
        "mentions": [*first["mentions"], mention("fake", "Иван Иванович Иванов", "И. Ивановъ")],
        "facts": [
            claim("i", "given_name", "Иван", "И. Ивановъ"),
            claim("i", "birth_date", "1860", text),
            claim("i", "residence", "Москва", text),
            claim("i", "father", "Пётръ", text, "p"),
        ],
    }
    result, calls = run(text, first, second)
    assert len(prompts(calls)) == 2
    (review,) = result.reviews
    assert review.status == "partial" and review.issues
    assert len(review.mentions) == 2 and not review.facts
    assert len(result.mentions) == 2 and not result.facts


def test_name_components_and_explicit_family_relations_are_reviewed_with_both_participants():
    text = "Пётръ Ивановичъ Сидоровъ сынъ Иванъ Сидоровъ"
    first = {"mentions": [mention("s", "Пётръ Ивановичъ Сидоровъ")], "facts": []}
    # Omitted partial names require role context; the first pass has also omitted this full-name fact.
    first["mentions"].append(mention("f", "Иванъ Сидоровъ"))
    second = {
        **first,
        "facts": [
            claim("s", "surname", "Сидоровъ", "Пётръ Ивановичъ Сидоровъ"),
            claim("s", "parent", "Иванъ Сидоровъ", text, "f"),
        ],
    }
    fragment = OCRFragment(kind="line", text=text, order=0, confidence=0.3)
    result, _ = run(text, first, second, fragments=[fragment])
    assert {f.predicate for f in result.facts} == {"surname", "parent"}
    assert {f.predicate for f in result.reviews[0].facts} == {"surname", "parent"}
    relation = next(f for f in result.reviews[0].facts if f.predicate == "parent")
    assert relation.value.original == "Иванъ Сидоровъ"
    assert relation.depends_on_ids[-1] in {m.id for m in result.reviews[0].mentions}


@pytest.mark.parametrize("confidence,status", [(0.2, None), (None, "review_required")])
def test_ocr_metadata_triggers_only_its_overlapping_record(confidence, status):
    name = "Иванъ Петровичъ Сидоровъ"
    text = f"{name} родился 1860"
    output = {"mentions": [mention("p", name)], "facts": [claim("p", "birth_date", "1860", text)]}
    fragment = OCRFragment(
        kind="line", text=text, order=0, confidence=confidence, review_status=status
    )
    result, calls = run(text, output, fragments=[fragment])
    assert len(prompts(calls)) == 2 and result.reviews[0].reasons == ["ocr_uncertain"]
    assert "bbox" not in str(prompt_input(calls[-1][1]))


def test_explicit_low_confidence_is_selected_but_default_half_is_not_a_blanket_trigger():
    text = "Иван Петрович Сидоров"
    request = source(text, "other")
    unit = RecordUnit([(0, len(text))])
    projected = project(request, unit, ExtractedRecord(mentions=[mention("p", text)], facts=[]))
    assert not select_review(request, unit, projected)
    next(iter(projected.mentions.values()))[0].confidence = 0.1
    assert {f.code for f in select_review(request, unit, projected)} == {"low_confidence"}


def test_chronological_conflict_is_retained_and_reviewed():
    name = "Иван Петрович Сидоров"
    birth = f"{name} родился 1900"
    death = "Дата смерти: 1890"
    text = "Запись №1. Смерть\nУмерший: " + birth + "\n" + death
    output = {
        "mentions": [mention("p", name)],
        "facts": [claim("p", "birth_date", "1900", birth), claim("p", "death_date", "1890", death)],
    }
    result, calls = run(text, output, kind="metric_book")
    assert len(prompts(calls)) == 2 and "chronology_conflict" in result.reviews[0].reasons
    assert {f.value.value for f in result.facts} == {"1900", "1890"}


def test_same_event_conflicting_values_select_review_and_preserve_both_sources():
    name = "Иван Петрович Сидоров"
    # One mention, two explicit labeled fields in the same record.
    text = f"Запись №1. Рождение\nРодившийся: {name}\nДата рождения: 1860\nДата рождения: 1862"
    output = {
        "mentions": [mention("p", name)],
        "facts": [
            claim("p", "birth_date", "1860", "Дата рождения: 1860"),
            claim("p", "birth_date", "1862", "Дата рождения: 1862"),
        ],
    }
    result, _ = run(text, output, kind="metric_book")
    assert "conflicting_values" in result.reviews[0].reasons
    assert len(result.facts) == 2 and all(len(f.contradicts_ids) == 1 for f in result.facts)


def test_safe_unassigned_line_without_people_is_checked_without_neighbor_context():
    name = "Иван Петрович Сидоров"
    line = name + " место жительства: село Козловка"
    result, calls = run(line, {"mentions": [mention("p", name)], "facts": []}, kind="metric_book")
    assert len(prompts(calls)) == 1
    assert len(result.mentions) == 1 and not result.facts
    assert result.reviews[0].mentions[0].original_text == name
    assert result.records[0].mention_ids == [result.mentions[0].id]


def test_ambiguous_multiple_records_are_not_reinterpreted_as_one_review_scope():
    text = "Запись №5. Брак\nЖених: Иван; Невеста: Мария; Жених: Пётр; Невеста: Анна"
    result, calls = run(text, {"mentions": [], "facts": []}, kind="metric_book")
    assert not calls and not result.reviews


def test_context_keeps_headers_and_record_but_excludes_neighbor_record_and_ocr_geometry():
    first = "Запись №1. Рождение\nРодившийся: И. Ивановъ"
    second = "Запись №2. Рождение\nРодившийся: Николай Петрович Сидоров"

    def reply(body):
        segments = prompt_input(body)["segments"]
        name = "И. Ивановъ" if first in segments else "Николай Петрович Сидоров"
        return {"mentions": [mention("p", name)], "facts": []}

    runtime, calls = client(reply)
    result = QwenExtractor(runtime).extract(source(first + "\n" + second))
    assert len(result.reviews) == 1
    review_prompt = next(
        body
        for path, body in calls
        if path == "/v1/chat/completions"
        and "Дополнительная независимая проверка" in body["messages"][0]["content"]
    )
    assert prompt_input(review_prompt)["segments"] == [first]
    assert second not in str(review_prompt)


def test_unavailable_review_preserves_first_pass_and_does_not_retry_generation():
    name = "И. Ивановъ"
    replies = iter([{"mentions": [mention("p", name)], "facts": []}, httpx.Response(400)])
    runtime, calls = client(lambda _: next(replies))
    result = QwenExtractor(runtime).extract(source("Свидетель: " + name, "other"))
    assert len(prompts(calls)) == 2
    assert result.mentions[0].original_text == name
    assert result.reviews[0].status == "unavailable"


def test_record_too_large_for_review_is_explicitly_deferred_without_full_document_request():
    name = "И. Ивановъ"
    text = "Свидетель: " + name + "; " + "служебный текст " * 1000
    result, calls = run(text, {"mentions": [mention("p", name)], "facts": []})
    assert len(prompts(calls)) == 1
    assert result.reviews[0].status == "deferred"


@pytest.mark.parametrize("tamper", ["quote", "version", "entity", "context", "proposal"])
def test_serialized_review_cannot_forge_provenance(tamper):
    name = "И. Ивановъ"
    output = {"mentions": [mention("p", name)], "facts": []}
    result, _ = run("Свидетель: " + name, output)
    data = copy.deepcopy(result.model_dump())
    review = data["reviews"][0]
    if tamper == "quote":
        review["findings"][0]["citations"][0]["source_ref"]["quote"] = "не источник"
    elif tamper == "version":
        review["input_version_id"] = "another-input"
    elif tamper == "entity":
        review["findings"][0]["entity_ids"] = ["not-in-result"]
    elif tamper == "context":
        review["context"] = [{"start": 0, "end": 1}]
    else:
        review["mentions"][0]["source_refs"][0]["quote"] = "не источник"
    with pytest.raises(ValidationError):
        ExtractionResult.model_validate(data)


def test_model_can_supply_low_confidence_without_changing_the_required_wire_fields():
    name = "Иван Петрович Сидоров"
    output = {"mentions": [{**mention("p", name), "confidence": 0.2}], "facts": []}
    result, calls = run(name, output)
    assert len(prompts(calls)) == 2
    assert result.mentions[0].confidence == 0.2
    assert result.reviews[0].reasons == ["low_confidence"]


def test_name_correction_is_bound_to_the_same_source_occurrence_not_an_identity_merge():
    name = "Иван Петрович Сидоров"
    first = {"mentions": [mention("p", "Иван")], "facts": []}
    second = {"mentions": [mention("p", name)], "facts": []}
    result, calls = run(name, first, second)
    assert len(prompts(calls)) == 2
    assert result.mentions[0].original_text == "Иван"
    (review,) = result.reviews
    corrections = [f for f in review.findings if f.assessment == "correction"]
    assert len(corrections) == 1
    assert corrections[0].entity_ids == [result.mentions[0].id]
    assert corrections[0].proposal_ids == [review.mentions[0].id]
    assert review.mentions[0].person_id is None


def test_missed_second_person_in_a_role_list_is_selected():
    text = "Свидетели: Иван Сидоров и Пётр Козлов"
    first = {"mentions": [mention("i", "Иван Сидоров")], "facts": []}
    second = {"mentions": [*first["mentions"], mention("p", "Пётр Козлов")], "facts": []}
    result, calls = run(text, first, second)
    assert len(prompts(calls)) == 2
    assert "missing_person" in result.reviews[0].reasons
    assert len(result.mentions) == len(result.reviews[0].mentions) == 2


def test_parent_born_after_child_gets_chronology_review_without_resolving_identity():
    child, parent = "Петр Иванович Сидоров", "Иван Петрович Сидоров"
    father_line = f"Отец: {parent} родился 1880"
    text = f"Запись №1. Рождение\nРодившийся: {child}\nДата рождения: 1860\n" + father_line
    output = {
        "mentions": [mention("c", child), mention("f", parent)],
        "facts": [
            claim("c", "birth_date", "1860", "Дата рождения: 1860"),
            claim("f", "birth_date", "1880", father_line),
            claim("c", "father", parent, father_line, "f"),
        ],
    }
    result, calls = run(text, output, kind="metric_book")
    assert len(prompts(calls)) == 2
    assert "chronology_conflict" in result.reviews[0].reasons
    assert len(result.facts) == 3 and all(m.person_id is None for m in result.mentions)


def test_review_preserves_section_header_but_never_extracts_a_person_from_it():
    first, second = "1. Родившийся: И. Ивановъ", "2. Родившийся: Николай Петрович Сидоров"
    text = "Рождение\n" + first + "\n" + second

    def reply(body):
        (segment,) = prompt_input(body)["segments"]
        name = "И. Ивановъ" if segment == first else "Николай Петрович Сидоров"
        return {"mentions": [mention("p", name)], "facts": []}

    runtime, calls = client(reply)
    result = QwenExtractor(runtime).extract(source(text))
    reviewed = [
        body
        for path, body in calls
        if path == "/v1/chat/completions"
        and "Дополнительная независимая проверка" in body["messages"][0]["content"]
    ]
    assert len(reviewed) == 1
    payload = prompt_input(reviewed[0])
    assert payload["headers"] == ["Рождение"] and payload["segments"] == [first]
    assert result.reviews[0].context[-1].start == 0


def test_same_name_at_distinct_positions_is_not_a_name_correction_or_merge():
    name = "Иван Петрович Сидоров"
    text = "Свидетели: " + name + "; Поручители: " + name
    first_quote, second_quote = text.split("; ")
    first = {"mentions": [mention("i", name, first_quote)], "facts": []}
    second = {"mentions": [*first["mentions"], mention("j", name, second_quote)], "facts": []}
    result, _ = run(text, first, second)
    (review,) = result.reviews
    assert len(review.mentions) == 2 and len({m.id for m in review.mentions}) == 2
    assert all(f.assessment != "correction" for f in review.findings)
    assert any(
        f.assessment == "missing" and f.proposal_ids == [review.mentions[1].id]
        for f in review.findings
    )


def test_review_runs_one_exact_context_preflight_and_fails_closed_when_it_does_not_fit():
    name = "И. Ивановъ"
    runtime, calls = client(
        {"mentions": [mention("p", name)], "facts": []}, context_tokens=512, max_tokens=128
    )
    original_post = runtime._post
    tokenizations = 0

    def post(client, path, data):
        nonlocal tokenizations
        result = original_post(client, path, data)
        if path == "/tokenize":
            tokenizations += 1
            return {"tokens": [1] * (30 if tokenizations == 1 else 500)}
        return result

    runtime._post = post
    result = QwenExtractor(runtime).extract(source("Свидетель: " + name, "other"))
    assert len(prompts(calls)) == 1 and tokenizations == 2
    assert result.reviews[0].status == "unavailable"
    assert result.mentions[0].original_text == name


def test_swapped_name_components_get_source_cited_corrections():
    name = "Петровъ Иванъ Петровичъ"
    first = {
        "mentions": [mention("p", name)],
        "facts": [claim("p", "given_name", "Петровичъ", name)],
    }
    second = {"mentions": [mention("p", name)], "facts": [claim("p", "given_name", "Иванъ", name)]}
    result, calls = run(name, first, second)
    assert len(prompts(calls)) == 2
    assert "inconsistent_name_component" in result.reviews[0].reasons
    assert result.facts[0].value.original == "Петровичъ"
    assert result.reviews[0].facts[0].value.original == "Иванъ"
    (correction,) = [f for f in result.reviews[0].findings if f.assessment == "correction"]
    assert correction.entity_ids == [result.facts[0].id]
    assert correction.proposal_ids == [result.reviews[0].facts[0].id]
