"""Verify the complete Semantic path using archived and synthetic model replies."""

import json
from pathlib import Path
from threading import Event

import httpx
import pytest
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import ModelProfile, QwenClient, QwenSettings
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.semantic import MODE, SemanticExtractor
from genealogy_extraction.semantic_benchmark import accepted, replay_transport, run_case
from genealogy_extraction.semantic_contract import PROMPT
from genealogy_matching.models import MatchingDataset
from genealogy_matching.relationships import (
    build_context,
    context_from_extraction,
    extract_direct_evidence,
)

PEOPLE = ["Сергей Львович Жуков", "Ирина Сергеевна Миронова", "Роман Егорович Щукин"]
SOURCE = (
    "Сергей Львович Жуков родился 6 мая 1860 года. "
    "4 апреля 1880 года он женился на Ирине Сергеевне Мироновой. "
    "Свидетель — Роман Егорович Щукин."
)


def sample(text, **kwargs):
    return ExtractionRequest(
        source_id="source",
        document_id="document",
        page_id="page",
        input_version_id="v1",
        document_type="other",
        text=text,
        **kwargs,
    )


def reply(*people, parents=(), marriages=(), changes=()):
    return {
        "people": list(people),
        "parents": list(parents),
        "marriages": list(marriages),
        "surname_changes": list(changes),
    }


def completion(content, reason="stop"):
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": reason,
                    "message": {
                        "content": content
                        if isinstance(content, str)
                        else json.dumps(content, ensure_ascii=False),
                    },
                }
            ],
            "usage": {"prompt_tokens": 70, "completion_tokens": 30},
        },
    )


def extractor(generate, *, cancelled=None, tokenize=None, **settings):
    requests = []

    def handle(request):
        body = json.loads(request.content)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": body["messages"][-1]["content"]})
        if request.url.path == "/tokenize":
            count = tokenize(body["content"]) if tokenize else 70
            return httpx.Response(200, json={"tokens": [1] * count})
        if request.url.path == "/v1/chat/completions":
            requests.append(body)
            return generate(body)
        raise AssertionError(request.url.path)

    values = {"url": "http://local.invalid", "review_max_calls": 0, **settings}
    client = QwenClient(QwenSettings(**values), transport=httpx.MockTransport(handle))
    if cancelled:

        class Cancellable:
            def __init__(self, runtime):
                self.runtime = runtime
                self.settings = runtime.settings

            def check_cancelled(self):
                if cancelled.is_set():
                    raise TimeoutError("cancelled")

            def complete(self, *args, **kwargs):
                return self.runtime.complete(*args, cancelled=self.check_cancelled, **kwargs)

        client = Cancellable(client)
    return SemanticExtractor(client), requests


@pytest.mark.parametrize("case_id", ["chronicle", "control"])
def test_research_replay_to_artifact(case_id):
    cases = json.loads(
        (Path(__file__).parent / "fixtures/semantic-research.json").read_text(encoding="utf-8")
    )
    case = cases[case_id]
    run = run_case(
        case_id,
        case,
        "semantic",
        QwenSettings(url="http://local.invalid"),
        transport=replay_transport(case),
    )
    assert accepted(run)
    assert run["generated"] == 1
    assert run["raw"]["categories"] == run["final"]["categories"]
    assert run["evidence"]["proposed_facts"] == (51 if case_id == "chronicle" else 12)


def test_fabricated_participation_and_wrong_event_dates_are_rejected():
    proposal = reply(
        (8, PEOPLE[0], "1880-04-04", None),
        (6, PEOPLE[1], None, None),
        (9, PEOPLE[2], "1860-05-06", None),
        (1, "Инна Львовна Галкина", None, None),
        parents=[(6, 9)],
        marriages=[(8, 6, "1860-05-06"), (8, 9, None)],
    )
    provider, calls = extractor(lambda _: completion(proposal))
    result = provider.extract(sample(SOURCE))
    assert {m.name.value for m in result.mentions} == set(PEOPLE)
    assert [f.predicate for f in result.facts] == ["spouse"]
    spouse = result.facts[0]
    assert spouse.status == "proposed"
    assert "он женился на Ирине Сергеевне Мироновой" in spouse.source_refs[0].quote
    assert result.diagnostics.reason_counts == {
        "absent": 3,
        "contradiction": 2,
        "identity_absent": 1,
    }
    assert {finding.code for finding in result.reviews[0].findings} == {
        "semantic_contradiction",
        "semantic_absent",
    }
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert calls[0]["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize(
    ("payload", "finish", "issue"),
    [
        ("{", "stop", "invalid_output"),
        (
            '{"people":[],"people":[],"parents":[],"marriages":[],"surname_changes":[]}',
            "stop",
            "invalid_output",
        ),
        ({**reply(), "extra": True}, "stop", "invalid_output"),
        (reply((True, PEOPLE[0], None, None)), "stop", "invalid_output"),
        (reply((1, PEOPLE[0], None, None), (1, PEOPLE[1], None, None)), "stop", "invalid_output"),
        (reply((1, PEOPLE[0], None, None), parents=[(1, 2)]), "stop", "invalid_output"),
        (reply((1, PEOPLE[0], "1860-02-31", None)), "stop", "invalid_output"),
        (reply((1, PEOPLE[0], None, None)), "length", "generation_limit"),
    ],
)
def test_invalid_wire_is_diagnosed_without_unverified_output(payload, finish, issue):
    provider, calls = extractor(lambda _: completion(payload, finish))
    result = provider.extract(sample(f"{PEOPLE[0]}."))
    assert not result.mentions and not result.facts
    assert result.reviews[0].termination_reason == issue
    assert len(calls) == 1


def test_implication_negative_and_directional_relations():
    text = (
        "Ирина Сергеевна Миронова — мать Дарьи Матвеевны Мироновой. "
        "Сергей Львович Жуков не был отцом Ирины Сергеевны Мироновой."
    )
    proposal = reply(
        (1, PEOPLE[0], None, None),
        (2, PEOPLE[1], None, None),
        (3, "Дарья Матвеевна Миронова", None, None),
        parents=[(2, 1), (2, 3), (3, 2)],
    )
    provider, _ = extractor(lambda _: completion(proposal))
    result = provider.extract(sample(text))
    assert len(result.facts) == 1
    assert result.facts[0].subject_id == next(
        m.id for m in result.mentions if m.name.value == "Дарья Матвеевна Миронова"
    )
    assert result.diagnostics.reason_counts == {"contradiction": 2}


def test_wrong_pronoun_and_unobserved_full_name_are_ambiguous():
    proposal = reply(
        (1, PEOPLE[1], "1860-05-06", None),
        (2, PEOPLE[0], None, None),
        (3, PEOPLE[2], None, None),
        marriages=[(1, 3, None)],
    )
    text = (
        "Ирина Сергеевна Миронова родилась 6 мая 1860 года. "
        "Сергей Владиславович Белов посетил дом. "
        "Он женился на Романе Егоровиче Щукине."
    )
    provider, _ = extractor(lambda _: completion(proposal))
    result = provider.extract(sample(text))
    assert [f.predicate for f in result.facts] == ["birth_date"]
    assert PEOPLE[0] not in {m.name.value for m in result.mentions}


@pytest.mark.parametrize(
    ("text", "left", "right", "date"),
    [
        (
            "Сергей Львович Жуков (в семье Серёжа) родился в Москве. "
            "Серёжа 4 апреля 1880 года женился на Ирине Сергеевне Мироновой.",
            1,
            2,
            "1880-04-04",
        ),
        (
            "Ирина Сергеевна Миронова приняла фамилию Жукова. "
            "Ирина Сергеевна Жукова — мать Дарьи Матвеевны Мироновой.",
            2,
            3,
            None,
        ),
    ],
)
def test_explicit_alias_can_support_a_later_event(text, left, right, date):
    proposal = reply(
        (1, PEOPLE[0], None, None),
        (2, PEOPLE[1], None, None),
        (3, "Дарья Матвеевна Миронова", None, None),
        parents=[(right, left)] if date is None else [],
        marriages=[(left, right, date)] if date else [],
    )
    provider, _ = extractor(lambda _: completion(proposal))
    result = provider.extract(sample(text))
    predicate = "marriage_date" if date else "parent"
    (fact,) = [item for item in result.facts if item.predicate == predicate]
    assert fact.source_refs[0].quote == text


def test_conflicting_births_and_unresolved_namesakes_are_not_merged():
    full = PEOPLE[0]
    text = f"{full} родился 6 мая 1860 года. Другой {full} родился 7 мая 1860 года."
    provider, _ = extractor(lambda _: completion(reply((1, full, "1860-05-06", None))))
    result = provider.extract(sample(text))
    assert result.mentions == result.facts == []
    assert result.diagnostics.reason_counts["identity_ambiguous"] == 1
    provider, _ = extractor(
        lambda _: completion(reply((1, full, None, None), (2, full, None, None)))
    )
    result = provider.extract(sample(text))
    assert result.mentions == result.facts == []
    assert result.diagnostics.reason_counts["identity_ambiguous"] == 2
    assert len(result.reviews[0].findings) == 2


def test_dates_and_place_original_with_orthography_and_short_mentions():
    text = (
        "Въ селе Вязовка 03.03.1896 родился Сергѣй Львовичъ Жуковъ. "
        "С. Л. Жуков 12 августа 1918 года женился на Ирине Сергеевне Мироновой."
    )
    proposal = reply(
        (41, PEOPLE[0], "1896-03-03", "село Вязовка"),
        (79, PEOPLE[1], None, None),
        marriages=[(79, 41, "1918-08-12"), (41, 79, "1918-08-12")],
    )
    provider, _ = extractor(lambda _: completion(proposal))
    result = ExtractionResult.model_validate_json(provider.extract(sample(text)).model_dump_json())
    assert len(result.mentions) == 2
    assert result.mentions[0].original_text == "Сергѣй Львовичъ Жуковъ"
    assert {f.predicate for f in result.facts} == {
        "birth_date",
        "birth_place",
        "spouse",
        "marriage_date",
    }
    place = next(f for f in result.facts if f.predicate == "birth_place")
    assert (place.value.value, place.value.original) == ("Вязовка", "селе Вязовка")


@pytest.mark.parametrize("document_type", ["metric_book", "revision_list", "newspaper"])
def test_structured_sources_use_existing_standard(monkeypatch, document_type):
    observed = []

    def standard(self, request):
        observed.append(request)
        return type("Result", (), {"limitations": []})()

    monkeypatch.setattr(QwenExtractor, "extract", standard)
    provider, calls = extractor(
        lambda _: pytest.fail("Semantic should not generate for this layout")
    )
    request = sample("Документ").model_copy(update={"document_type": document_type})
    result = provider.extract(request)
    assert observed == [request] and not calls
    assert result.limitations == [f"{MODE} fallback: standard (document_type)"]


@pytest.mark.parametrize(
    ("text", "structure", "reason"),
    [
        ("Иван\tДмитрий\tПётр", None, "source_layout"),
        ("Лист архива", {"columns": 2}, "source_layout"),
        ("Глеб умер в 1883 году.", None, "unsupported_predicate"),
        ("Яков и Дарья были братом и сестрой.", None, "unsupported_predicate"),
    ],
)
def test_routing_is_visible(monkeypatch, text, structure, reason):
    monkeypatch.setattr(
        QwenExtractor, "extract", lambda *_: type("Result", (), {"limitations": []})()
    )
    provider, calls = extractor(lambda _: pytest.fail("Should delegate to Standard"))
    result = provider.extract(sample(text, structure=structure))
    assert result.limitations == [f"{MODE} fallback: standard ({reason})"]
    assert not calls


def test_long_document_local_ids_and_resume_preserve_completed_windows():
    first = f"{PEOPLE[0]} родился 6 мая 1860 года."
    second = f"{PEOPLE[1]} родилась 5 января 1869 года."
    frozen = sample(first + "\n\n" + second)
    fail = True

    def tokenize(prompt):
        source = prompt.removeprefix(PROMPT)
        return 800 if all(name in source for name in PEOPLE[:2]) else 32

    def generate(body):
        if PEOPLE[0] in body["messages"][0]["content"]:
            return completion(reply((1, PEOPLE[0], "1860-05-06", None)))
        if fail:
            return httpx.Response(503)
        return completion(reply((1, PEOPLE[1], "1869-01-05", None)))

    provider, calls = extractor(generate, tokenize=tokenize, context_tokens=900, max_tokens=650)
    saved = provider.extract(frozen)
    assert len(saved.mentions) == 1 and len(calls) == 2
    assert [review.status for review in saved.reviews] == ["completed", "unavailable"]
    assert saved.diagnostics.semantic_covered_chars < len(frozen.text)
    fail = False
    provider.resume_from = ExtractionResult.model_validate_json(saved.model_dump_json())
    result = provider.extract(frozen)
    assert len(calls) == 3
    assert [review.status for review in result.reviews] == ["completed", "completed"]
    assert result.mentions[0] == saved.mentions[0]
    assert result.facts[0] == saved.facts[0]
    assert len({m.id for m in result.mentions}) == 2
    assert result.diagnostics.semantic_covered_chars == len(frozen.text)


def test_cancellation_between_generations():
    cancelled = Event()

    def generate(_):
        cancelled.set()
        return completion(reply((1, PEOPLE[0], "1860-05-06", None)))

    provider, calls = extractor(generate, cancelled=cancelled)
    with pytest.raises(TimeoutError, match="cancelled"):
        provider.extract(sample(SOURCE))
    assert len(calls) == 1


@pytest.mark.parametrize("verbatim", [True, False])
def test_reviewer_is_local_and_cannot_approve_fabricated_quote(verbatim):
    source = f"{PEOPLE[0]} родился 6 мая 1860 года."

    def generate(body):
        if body["model"] != "local-reviewer":
            return completion(reply((1, PEOPLE[0], "1860-05-07", None)))
        payload = json.loads(body["messages"][-1]["content"].removesuffix("/no_think").strip())
        assert payload["person"] == PEOPLE[0] and payload["text"] == source
        assert body["max_tokens"] <= 192
        return completion(
            {
                "text": "6 мая 1860 года" if verbatim else "7 мая 1860 года",
                "start": source.index("6 мая"),
            }
        )

    provider, calls = extractor(
        generate, review_max_calls=8, reviewer=ModelProfile(model="local-reviewer")
    )
    result = provider.extract(sample(source))
    assert [call["model"] for call in calls] == ["qwen3-8b", "local-reviewer"]
    assert result.diagnostics.review_calls == 1
    assert [fact.value.value for fact in result.facts] == (["1860-05-06"] if verbatim else [])
    assert result.diagnostics.accepted_changes == int(verbatim)
    assert result.diagnostics.rejected_changes == int(not verbatim)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Неверно утверждение, что Сергей Львович Жуков родился 6 мая 1860 года.", "contradiction"),
        (
            "Сергей Львович Жуков родился 6 мая 1860 года. "
            "Опровергнута запись, что Сергей Львович Жуков родился 6 мая 1860 года.",
            "contradiction",
        ),
        ("По-видимому, Сергей Львович Жуков родился 6 мая 1860 года.", "ambiguous"),
        ("Якобы Сергей Львович Жуков родился 6 мая 1860 года.", "ambiguous"),
    ],
)
def test_nonasserted_birth_never_leaves_grounding(text, reason):
    runtime, calls = extractor(lambda _: completion(reply((1, PEOPLE[0], "1860-05-06", None))))
    result = runtime.extract(sample(text))
    assert not result.facts
    assert len(calls) == 1
    assert result.diagnostics.reason_counts[reason] == 1
    assert any(f.code == f"semantic_{reason}" for f in result.reviews[0].findings)


def test_explicit_denial_in_another_window_vetoes_birth():
    affirmed = f"{PEOPLE[0]} родился 6 мая 1860 года."
    denied = f"Опровергнута запись, что {PEOPLE[0]} родился 6 мая 1860 года."
    lookup = reply((1, PEOPLE[0], "1860-05-06", None))
    runtime, calls = extractor(
        lambda _: completion(lookup),
        context_tokens=900,
        max_tokens=650,
        tokenize=lambda prompt: 800 if prompt.count("6 мая 1860 года") == 2 else 30,
    )
    result = runtime.extract(sample(affirmed + "\n\n" + denied))
    assert len(calls) == 2
    assert not result.facts
    assert result.diagnostics.reason_counts["contradiction"] == 2


def test_lone_son_clause_does_not_absorb_neighbour():
    text = (
        "У Виктора Львовича Жукова был сын: Роман Викторович Жуков; "
        "Ольга Егоровна Щукина была их соседкой."
    )
    people = [
        (1, "Виктор Львович Жуков", None, None),
        (2, "Роман Викторович Жуков", None, None),
        (3, "Ольга Егоровна Щукина", None, None),
    ]
    runtime, _ = extractor(lambda _: completion(reply(*people, parents=[(2, 1), (3, 1)])))
    dataset = context_from_extraction(runtime.extract(sample(text)))
    (link,) = extract_direct_evidence(dataset).proposals
    assert link.subject.mention_id == dataset.dataset.facts[0].related_mention_id
    assert link.object.mention_id == dataset.dataset.facts[0].subject_id
    assert link.relationship.kind == "parent" and link.status == "proposed"


@pytest.mark.parametrize(
    ("known", "omitted", "short"),
    [
        ("Мария Алексеевна Корнеева", "Мария Антоновна Савина", "Мария"),
        ("Фёдор Григорьевич Литвинов", "Филипп Григорьевич Литвинов", "Ф. Г. Литвинов"),
    ],
)
def test_short_name_does_not_resolve_on_an_incomplete_model_person_list(known, omitted, short):
    child = "Дарья Матвеевна Савина"
    text = f"{known} работал в конторе. {omitted} приехал. {short} — родитель {child}."
    runtime, _ = extractor(
        lambda _: completion(
            reply((1, known, None, None), (2, child, None, None), parents=[(2, 1)])
        )
    )
    result = runtime.extract(sample(text))
    assert not result.facts
    assert result.diagnostics.reason_counts["ambiguous"] == 1
    assert not extract_direct_evidence(context_from_extraction(result)).proposals


@pytest.mark.parametrize("case_id", ["notary-chronicle", "neighbor-ledger"])
def test_independent_p0_documents(case_id):
    cases = json.loads(
        (Path(__file__).parent / "fixtures/semantic-p0-independent.json").read_text(
            encoding="utf-8"
        )
    )
    case = cases[case_id]
    run = run_case(
        case_id,
        case,
        "semantic",
        QwenSettings(url="http://local.invalid", review_max_calls=0),
        transport=replay_transport(case),
    )
    assert run["generated"] == 1
    for stage in (
        run["final"]["categories"],
        run["genealogy"]["graph"],
        run["genealogy"]["adapter"],
    ):
        assert all(m["fp"] == m["fn"] == 0 for m in stage.values())
    assert run["genealogy"]["exact_relationship_evidence"] == run["genealogy"]["proposed"]
    if case_id == "neighbor-ledger":
        assert run["status"] == "partial"
        assert run["raw"]["categories"]["parents"]["fp"] == 1
        assert run["raw"]["categories"]["birth_dates"]["fp"] == 1


def test_semantic_graph_replays_proof_and_rejects_reassigned_target():
    child, father, witness = PEOPLE
    text = f"{father} — мать {child}. Свидетель — {witness}."
    provider, _ = extractor(
        lambda _: completion(
            reply(
                (1, child, None, None),
                (2, father, None, None),
                (3, witness, None, None),
                parents=[(1, 2)],
            )
        )
    )
    original = provider.extract(sample(text))
    ids = {m.name.value: m.id for m in original.mentions}
    (relation,) = original.facts
    data = original.model_dump(mode="json")
    data["facts"][0]["depends_on_ids"] = [
        original.request.input_version_id,
        relation.subject_id,
        ids[witness],
    ]
    context = context_from_extraction(data)
    assert context.dataset.facts[0].related_mention_id is None
    assert not extract_direct_evidence(context).proposals

    # A directly fabricated MatchingDataset also has to pass source replay.
    dataset = context.dataset.model_dump(mode="json")
    dataset["facts"][0]["related_mention_id"] = ids[witness]
    assert not extract_direct_evidence(
        build_context(MatchingDataset.model_validate(dataset))
    ).proposals


def test_cancellation_during_grounding_reuses_the_extractor_reply(monkeypatch):
    from genealogy_extraction import semantic

    body = reply((1, PEOPLE[0], "1860-05-06", None))
    runtime, calls = extractor(lambda _: completion(body))
    frozen = sample(f"{PEOPLE[0]} родился 6 мая 1860 года.")
    real = semantic.window_grounding

    def interrupt(*args):
        raise TimeoutError("grounding cancelled")

    with monkeypatch.context() as session:
        session.setattr(semantic, "window_grounding", interrupt)
        saved = runtime.extract(frozen)
    assert saved.reviews[0].semantic_window.phase == "extracted"
    assert saved.reviews[0].termination_reason == "grounding_cancelled"
    assert not saved.facts and not saved.mentions
    runtime.resume_from = ExtractionResult.model_validate_json(saved.model_dump_json())
    assert semantic.window_grounding is real
    finished = runtime.extract(frozen)
    assert len(calls) == 1
    assert [fact.value.value for fact in finished.facts] == ["1860-05-06"]
    assert finished.reviews[0].status == "completed"


@pytest.mark.parametrize("failure", ["503", "read_error"])
def test_reviewer_resume_keeps_completed_checks_and_facts(failure):
    first = f"{PEOPLE[0]} родился 6 мая 1860 года."
    second = f"{PEOPLE[1]} родилась 10 июня 1864 года."
    frozen = sample(first + " " + second)
    seen = []

    def generate(body):
        if body["model"] != "local-reviewer":
            seen.append("primary")
            return completion(
                reply((1, PEOPLE[0], "1860-05-07", None), (2, PEOPLE[1], "1864-06-11", None))
            )
        data = json.loads(body["messages"][-1]["content"].removesuffix("/no_think").strip())
        text = data["text"]
        name = data["person"]
        seen.append(name)
        if name == PEOPLE[1] and seen.count(name) == 1:
            if failure == "503":
                return httpx.Response(503)
            raise httpx.ReadError("synthetic read interruption")
        quote = "6 мая 1860 года" if name == PEOPLE[0] else "10 июня 1864 года"
        return completion({"text": quote, "start": text.index(quote)})

    provider, _ = extractor(
        generate, review_max_calls=2, reviewer=ModelProfile(model="local-reviewer")
    )
    saved = provider.extract(frozen)
    assert saved.reviews[0].status == "partial"
    assert saved.reviews[0].semantic_window.phase == "review_pending"
    assert [f.value.value for f in saved.facts] == ["1860-05-06"]
    provider.resume_from = ExtractionResult.model_validate_json(saved.model_dump_json())
    resumed = provider.extract(frozen)
    assert seen == ["primary", PEOPLE[0], PEOPLE[1], PEOPLE[1]]
    assert resumed.reviews[0].status == "completed"
    assert resumed.facts[0] == saved.facts[0]
    assert {f.value.value for f in resumed.facts} == {"1860-05-06", "1864-06-10"}
    provider.resume_from = resumed
    replayed = provider.extract(frozen)
    assert seen == ["primary", PEOPLE[0], PEOPLE[1], PEOPLE[1]]
    assert replayed.facts == resumed.facts and replayed.spans == resumed.spans
