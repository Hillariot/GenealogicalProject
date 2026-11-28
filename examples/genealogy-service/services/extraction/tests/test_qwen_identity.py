"""Regression cases for the identity assessment, reviewed inputs, and real blocking code."""

import json
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace

import pytest
from genealogy_extraction import benchmark
from genealogy_extraction.benchmark import (
    evaluate,
    first_verified_predictions,
    load_cases,
    predictions,
    raw_predictions,
)
from genealogy_extraction.benchmark_audit import stage_errors, telemetry_summary
from genealogy_extraction.identity_evidence import comparison_signals
from genealogy_extraction.matching_benchmark import load_pairs, pair_metrics, replay
from genealogy_extraction.qwen import QwenInvalidOutput
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.qwen_matching import assess_pair, assess_pair_baseline
from genealogy_extraction.records import link_continuations
from test_qwen import GOLD, client, source
from test_qwen_quality import claim, mention

EXPERIMENT = Path(__file__).parents[1] / "experiment"
GOLD_PATH = EXPERIMENT / "kozlovka-gold.json"
PAIRS_PATH = EXPERIMENT / "identity-pairs-ext10.json"


def cases():
    return load_pairs(PAIRS_PATH, GOLD_PATH)


def proposal(decision, supporting=(), conflicts=()):
    def cites(pairs):
        return [
            {"left_id": x, "right_id": y, "reason": "Непроверенное модельное объяснение"}
            for x, y in pairs
        ]

    return {"decision": decision, "supporting": cites(supporting), "conflicts": cites(conflicts)}


@pytest.mark.parametrize("case_id", [case["id"] for case, _, _ in cases()])
def test_all_reviewed_pair_behaviors(case_id):
    case, left, right = next((case, a, b) for case, a, b in cases() if case["id"] == case_id)
    _, _, signals, _, _ = comparison_signals(left, right)
    supported = [pair for pair, kind in signals.items() if kind in {"name", "vital", "family"}]
    contradictions = [
        pair
        for pair, kind in signals.items()
        if kind in {"date_conflict", "parent_conflict", "life_conflict", "spouse_review"}
    ]
    expected = case["expected"]
    hypotheses = "same_person" if expected == "uncertain" else expected
    runtime, calls = client(proposal(hypotheses, supported, contradictions))
    picked = assess_pair(runtime, left, right)
    assert picked["decision"] == expected and picked["status"] == "proposed"
    assert sum(route == "/v1/chat/completions" for route, _ in calls) == 1
    assert all(
        entry["left_sources"] and entry["right_sources"] and "Непроверенное" not in entry["reason"]
        for entry in picked["supporting"] + picked["conflicts"]
    )
    if case_id == "repeated-marriage":
        assert any("повторный" in e["reason"] for e in picked["conflicts"])


def test_qwen_assertion_about_same_name_is_never_enough_and_false_citations_fail():
    _, left, right = next(entry for entry in cases() if entry[0]["id"] == "only-name")
    names = (left["mention_id"], right["mention_id"])
    runtime, _ = client(proposal("same_person", [names]))
    assert assess_pair(runtime, left, right)["decision"] == "uncertain"
    assert assess_pair_baseline(runtime, left, right)["decision"] == "same_person"

    runtime, _ = client(proposal("same_person", [(names[0], "foreign-page")]))
    with pytest.raises(QwenInvalidOutput):
        assess_pair(runtime, left, right)


def test_explicit_parenthetical_birth_year_from_kozlovka_belongs_to_groom():
    case = next(case for case in GOLD["cases"] if case["id"] == "marriage-73")
    father, groom, *_ = case["mentions"]
    runtime, _ = client(
        {
            "mentions": [mention("p", father), mention("g", groom)],
            "facts": [
                claim("p", "birth_date", "1856", "1856 г.р."),
                claim("g", "birth_date", "1856", "1856 г.р."),
            ],
        }
    )
    result = QwenExtractor(runtime).extract(source(case["text"]))
    (birth_year,) = result.facts
    assert birth_year.subject_id == result.mentions[1].id
    assert birth_year.value.value == "1856"
    assert groom in birth_year.source_refs[0].quote


def test_conflict_is_preserved_when_model_attempts_false_merge():
    _, left, right = next(entry for entry in cases() if entry[0]["id"] == "namesake-children")
    names = (left["mention_id"], right["mention_id"])
    runtime, _ = client(proposal("same_person", [names]))
    result = assess_pair(runtime, left, right)
    assert result["decision"] == "uncertain"
    assert len(result["conflicts"]) == 1
    assert "Пётръ" in result["conflicts"][0]["left_sources"][0]["quote"]
    assert "Николай" in result["conflicts"][0]["right_sources"][0]["quote"]


def test_unsupported_parent_and_date_are_withheld_from_the_prompt():
    _, left, right = next(entry for entry in cases() if entry[0]["id"] == "conflicting-dates")
    fact = left["evidence"]["dates-a-birth"]
    fact["value"]["value"] = "1872-02-01"
    calls = []

    def complete(prompt, payload, response_type):
        calls.append(payload)
        return response_type.model_validate(proposal("uncertain"))

    result = assess_pair(SimpleNamespace(complete=complete), left, right)
    assert "dates-a-birth" not in calls[0]["left"]["evidence"]
    assert result["decision"] == "uncertain" and not result["conflicts"]


def test_continuation_carries_local_relative_evidence_into_proposed_comparison():
    adapters = pytest.importorskip("genealogy_matching.adapters")
    first = "Запись №7. Рождение\nМладенец: Иванъ Сидоровъ\nОтец: Пётръ Васильевъ"
    second = "Продолжение записи №7. Рождение\nМладенец: Иван Сидоров\nОтец: Петр Васильев"

    def extract(text, page, child, parent):
        runtime, _ = client(
            {
                "mentions": [mention("i", child), mention("p", parent)],
                "facts": [claim("i", "father", parent, "Отец: " + parent, "p")],
            }
        )
        return QwenExtractor(runtime).extract(source(text, page=page))

    a = extract(first, 1, "Иванъ Сидоровъ", "Пётръ Васильевъ")
    b = extract(second, 2, "Иван Сидоров", "Петр Васильев")
    a, b = link_continuations([a, b])
    assert b.records[0].continuation_of.source_ref.page_id == a.request.page_id

    def as_side(result):
        converted = adapters.from_extraction(result)
        person, parent = converted.mentions
        (fact,) = converted.facts
        assert fact.related_mention_id == parent.id
        assert person.original_text in fact.source_refs[0].quote
        return {
            "mention_id": person.id,
            "evidence": {
                person.id: {
                    "predicate": "name",
                    "value": person.name.model_dump(),
                    "source_refs": [ref.model_dump() for ref in person.source_refs],
                },
                fact.id: {
                    "predicate": fact.predicate,
                    "value": fact.value.model_dump(),
                    "source_refs": [ref.model_dump() for ref in fact.source_refs],
                },
            },
        }

    left, right = as_side(a), as_side(b)
    runtime, _ = client(proposal("same_person", [(a.facts[0].id, b.facts[0].id)]))
    found = assess_pair(runtime, left, right)
    assert found["decision"] == "same_person"
    assert found["supporting"][0]["right_sources"][0]["page_id"] == b.request.page_id
    assert all(m.person_id is None for item in (a, b) for m in item.mentions)


def test_production_blocking_on_prepared_names_does_not_require_morphology():
    c = pytest.importorskip("genealogy_matching.candidates")
    p = pytest.importorskip("genealogy_matching.preparation")
    n = pytest.importorskip("genealogy_matching.names")
    m = pytest.importorskip("genealogy_matching.models")

    def normalized(raw):
        lexical = n.normalize_text(raw)
        variant = n.SearchVariant(value=lexical.key, kind="orthographic", explanation="Fixture")
        return lexical.model_copy(update={"variants": (variant,)})

    # This is the persisted, normalized form passed to the actual blocker.
    def ready(pid, parts, page):
        raw = " ".join(parts)
        ref = m.SourceRef(source_id="archive", document_id="books", page_id=page, quote=raw)
        person = m.Mention(
            id=pid,
            name=m.UncertainValue(value=raw, original=raw, precision="exact"),
            original_text=raw,
            source_refs=(ref,),
            input_version_ids=("source",),
        )
        given, patronymic, surname = parts
        return p.PreparedRecord(
            record=m.MentionFacts(mention=person, facts=()),
            inputs=(),
            spans=(),
            name=normalized(raw),
            surname=normalized(surname),
            given_name=normalized(given),
            patronymic=normalized(patronymic),
            dictionary_version=n.RussianNameNormalizer().dictionary.version,
            input_status="available",
            extraction_version_id=None,
            artifact_sha256=None,
            source_snapshot=None,
            limitations=(),
        )

    primary = ready("iona-1877", ("Іона", "Сергѣевъ", "Дюжинькинъ"), "one")
    other = ready("other-name", ("Пётръ", "Андреевичъ", "Дюжинькинъ"), "two")
    repeated = ready("iona-1879", ("Иона", "Сергеев", "Дюжинькин"), "three")
    later = ready("iona-1882", ("Иона", "Сергѣевъ", "Дюжинькинъ"), "four")
    blocker = c.CollectionCandidateSource([primary, other, repeated, later])
    batch = blocker.candidates(primary, c.SearchConfig(max_candidates=2))
    assert {item.record.mention.id for item in batch.records} == {"iona-1879", "iona-1882"}
    assert batch.truncated


@pytest.mark.skipif(
    find_spec("pymorphy3") is None, reason="Full candidate preparation requires pymorphy3"
)
def test_unmodified_morphological_preparation_and_ranking_find_iona():
    c = pytest.importorskip("genealogy_matching.candidates")
    p = pytest.importorskip("genealogy_matching.preparation")
    a = pytest.importorskip("genealogy_matching.adapters")
    records = []
    for page, name in enumerate(
        ("Іона Сергѣевъ Дюжинькинъ", "Иона Сергеев Дюжинькин", "Иона Дюжинькин"), 1
    ):
        runtime, _ = client({"mentions": [mention("i", name)], "facts": []})
        result = QwenExtractor(runtime).extract(source(name, "other", page=page))
        records.extend(p.prepare_records(a.from_extraction(result)))
    ranked = c.MatchingEngine(c.CollectionCandidateSource(records)).search(records[0])
    assert records[1].record.mention.id in {
        candidate.candidate_id for candidate in ranked.candidates
    }
    assert ranked.status == "proposed"


def test_scoring_counts_lost_correct_values_and_does_not_drop_errors():
    request, coverage, expected = next(
        case for case in load_cases(GOLD_PATH) if case[0].page_id == "birth-165"
    )
    actual_text = request.text.strip()
    reply = {
        "mentions": [mention("o", "Ольга")],
        "facts": [
            claim("o", "birth_date", "1879-06-28", "ложная цитата"),
            claim("o", "birth_date", "1879-06-29", actual_text),
        ],
    }
    runtime, _ = client(reply)
    events = []
    result = QwenExtractor(runtime, observe=lambda *event: events.append(event)).extract(request)
    raw = raw_predictions(request, coverage, expected, events)
    final = predictions(result, coverage, expected)
    first = first_verified_predictions(request, coverage, expected, events)
    audit = stage_errors(raw, first, final, {k: expected[k] for k in coverage})
    assert audit["verifier_missed_correct_initial"] == 1
    assert not (
        raw_predictions(request, coverage, expected, events, require_quote=True)["birth_date"]
        & expected["birth_date"]
    )
    assert audit["removed_incorrect_initial"] >= 1
    assert (
        evaluate([result], [(request, coverage, expected)], raw=[events])["per_type"]["birth_date"][
            "tp"
        ]
        == 1
    )
    assert evaluate([None], [(request, coverage, expected)])["per_type"]["birth_date"]["fn"] == 1


def test_raw_literal_proof_surfaces_correct_date_rejected_by_lexical_verifier(tmp_path):
    text = "Иван явился на свет 20 марта 1860 г."
    path = tmp_path / "proof.json"
    path.write_text(
        json.dumps(
            {
                "review": "manual_source_review",
                "cases": [
                    {
                        "id": "omitted-birth-cue",
                        "document_type": "other",
                        "text": text,
                        "mentions": ["Иван"],
                        "coverage": ["mention", "birth_date"],
                        "facts": [["birth_date", "Иван", "1860-03-20", "exact"]],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    request, coverage, expected = next(load_cases(path))
    runtime, _ = client(
        {
            "mentions": [mention("i", "Иван")],
            "facts": [claim("i", "birth_date", "1860-03-20", text)],
        }
    )
    events = []
    result = QwenExtractor(runtime, observe=lambda *event: events.append(event)).extract(request)
    assert not result.facts
    model = raw_predictions(request, coverage, expected, events, require_quote=True)
    verified = first_verified_predictions(request, coverage, expected, events)
    assert (model["birth_date"] & expected["birth_date"]) - verified["birth_date"]


def test_pair_calibration_reports_before_after_and_false_rejections():
    _, left, right = next(entry for entry in cases() if entry[0]["id"] == "only-name")
    manifest = {"id": "gold", "expected": "same_person", "group": "false-rejection"}
    runtime, _ = client(proposal("same_person", [(left["mention_id"], right["mention_id"])]))
    usage = []
    runtime.telemetry = usage.append
    before = replay([(manifest, left, right)], assess_pair_baseline, runtime, 1, usage)
    assert before["verified"]["f1"] == 1
    usage.clear()
    after = replay([(manifest, left, right)], assess_pair, runtime, 1, usage)
    assert after["model"]["f1"] == 1
    assert after["verified"]["missed_matches"] == 1
    assert after["verification_changes"]["correct_raw_rejected"] == 1
    assert telemetry_summary(usage)["preflight_tokens"]["samples"] == 1
    assert telemetry_summary(usage)["completion_tokens"]["total"] is None
    errors = pair_metrics(
        [
            {"expected": "different_person", "actual": "same_person"},
            {"expected": "uncertain", "actual": "different_person"},
        ],
        "actual",
    )
    assert errors["false_merges"] == errors["wrong_definitive_on_uncertain_gold"] == 1


def test_extraction_benchmark_reports_event_scope_and_request_counts(tmp_path, monkeypatch):
    first = next(case for case in GOLD["cases"] if case["id"] == "birth-165")
    path = tmp_path / "gold.json"
    path.write_text(json.dumps({**GOLD, "cases": [first]}, ensure_ascii=False), encoding="utf-8")
    runtime, _ = client(
        {
            "mentions": [mention("o", "Ольга")],
            "facts": [claim("o", "birth_date", "1879-06-28", first["text"].strip())],
        }
    )

    def with_telemetry(settings, *, telemetry):
        assert settings == runtime.settings
        runtime.telemetry = telemetry
        return runtime

    monkeypatch.setattr(benchmark, "QwenClient", with_telemetry)
    result = benchmark.run("qwen", path, 1, qwen_settings=runtime.settings)
    assert result["verified_reference_values"] == 3
    assert result["event_quality"]["micro"]["tp"] == 1
    assert result["event_quality"]["micro"]["fn"] == 1
    assert result["raw_event_quality"]["micro"] == result["event_quality"]["micro"]
    assert result["qwen_requests"]["http_requests"]["/v1/chat/completions"] == 1


def test_gold_scope_numbering_does_not_hide_valid_examples():
    diagnostics = []
    results = list(load_cases(GOLD_PATH, source_issues=diagnostics))
    assert len(results) == len(GOLD["cases"])
    assert ("baptism-851", "source_date_missing_month") in {
        (diagnostic["case"], diagnostic["code"]) for diagnostic in diagnostics
    }
