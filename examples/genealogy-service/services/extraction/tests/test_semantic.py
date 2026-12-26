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
        "unconfirmed_relation": 3,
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
    assert not result.facts
    if isinstance(payload, dict) and (
        payload.get("parents")
        or len(payload.get("people", [])) == 2  # duplicate wire tags, independently grounded name
    ):
        assert len(result.mentions) == 1
        assert result.reviews[0].status == "partial"
    else:
        assert not result.mentions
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
    assert result.diagnostics.reason_counts == {"contradiction": 2, "unconfirmed_relation": 2}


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
        assert run["status"] == "complete"
        assert run["evidence"]["unsupported_claims"]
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


# Independent prose, no shared vocabulary or identifiers with the saved large document.
FAMILY = (
    "Тимур Данилович Лапин",
    "Юлия Игоревна Маслова",
    "Злата Тимуровна Лапина",
    "Вадим Тимурович Лапин",
)


def family_reply():
    return reply(
        *[(i, n, None, None) for i, n in enumerate(FAMILY, 1)],
        marriages=[(1, 2, "1922-03-17")],
        parents=[(3, 1), (3, 2), (4, 1), (4, 2)],
    )


@pytest.mark.parametrize(
    "record",
    [
        "Супруги — {1} и {0}. {1} родилась 2 мая 1900 года. Дата их брака — 17 марта 1922 года. Их дети: {2} и {3}.",
        "Муж — {0}. Жена — {1}. Свадьба состоялась 17.03.1922. Их дети: {2} и {3}.",
        "Дети — {2}, {3}. Мать — {1}. Отец — {0}. Дата свадьбы — 17 марта 1922 года. Супруги: {1} и {0}.",
        "17 марта 1922 года {0} и {1} обвенчались. Их дети: {2} и {3}.",
        "{0} и {1} 17 марта 1922 года заключили брак. У них было два ребенка: {2}, {3}.",
        "{0}, родившийся 1 мая 1897 года, и {1}, родившаяся 5 мая 1900 года, поженились 17 марта 1922 года. Их дети: {3}; {2}.",
        "Родители: {1} и {0}. Дети: {2} и {3}. {1} и {0} зарегистрировали брак 17 марта 1922 года.",
    ],
)
def test_family_event_order_and_date_positions(record):
    provider, calls = extractor(lambda _: completion(family_reply()))
    result = provider.extract(sample(record.format(*FAMILY)))
    assert not result.diagnostics.reason_counts
    assert len(result.facts) == 6
    context = context_from_extraction(result)
    proposals = extract_direct_evidence(context).proposals
    assert len(proposals) == 5 and len(calls) == 1
    assert [p.relationship.date.value for p in proposals if p.relationship.kind == "spouse"] == [
        "1922-03-17"
    ]


@pytest.mark.parametrize(
    "record",
    [
        "{0} и {1} не вступили в брак 17 марта 1922 года. Их дети: {2} и {3}.",
        "Возможно, супруги — {0} и {1}. Их дети: {2} и {3}.",
        "{0} и {1} вступили в брак с другими людьми. Их дети: {2} и {3}.",
        "Супруги — {0} и {1}. Свидетели уехали. Их дети: {2} и {3}.",
        "Супруги — {0} и {1}.\n\nИх дети: {2} и {3}.",
        "Родители: {0} и {1}. У них было трое детей: {2} и {3}.",
        "Родители: {0} и {1}. Дети: {2} и {3}. Родители: {0} и Майя Петровна Орлова.",
        "Супруги — {0} и {1}. Предположительно, их дети: {2} и {3}.",
    ],
)
def test_no_context_leaks_or_implicit_parents(record):
    answer = family_reply()
    answer["people"].append((5, "Майя Петровна Орлова", None, None))
    provider, calls = extractor(lambda _: completion(answer), review_max_calls=2)
    result = provider.extract(sample(record.format(*FAMILY)))
    assert not [f for f in result.facts if f.predicate in {"parent", "marriage_date"}]
    if "вступили" in record or "Возможно" in record:
        assert not result.facts
    assert len(calls) == 1
    assert result.diagnostics.semantic_decisions


def test_conflicting_marriage_dates_never_go_to_reviewer():
    text = f"{FAMILY[0]} и {FAMILY[1]} поженились 17 марта 1922 года. Дата их брака — 16 марта 1922 года."
    provider, calls = extractor(lambda _: completion(family_reply()), review_max_calls=2)
    result = provider.extract(sample(text))
    assert [f.predicate for f in result.facts] == ["spouse"]
    assert len(calls) == 1
    assert "conflicting_source_values" in {
        d["reason"] for d in result.diagnostics.semantic_decisions
    }


def test_birth_repair_requires_unambiguous_source():
    text = f"4 июня 1905 года {FAMILY[1]} родилась. {FAMILY[0]} родился 6 июля 1900 года. {FAMILY[0]} родился 7 июня 1900 года."
    answer = reply((1, FAMILY[1], "1905-04-06", None), (2, FAMILY[0], "1900-06-07", None))
    provider, calls = extractor(lambda _: completion(answer), review_max_calls=2)
    result = provider.extract(sample(text))
    assert [(f.value.value, f.value.original) for f in result.facts] == [
        ("1905-06-04", "4 июня 1905 года")
    ]
    assert len(calls) == 1
    assert result.diagnostics.semantic_stages["model_claims"]["corrected"] == 1
    assert result.diagnostics.semantic_decisions[0]["proposed"] == "1905-04-06"


@pytest.mark.parametrize(
    ("first", "second", "merged"),
    [
        ("{0} родился 02.01.1900.", "{0} родился 2 января 1900 года.", True),
        ("{0} упомянут.", "{0} упомянут вновь.", False),
        ("{0} упомянут.", "Тот же {0} упомянут вновь.", True),
        ("{0} упомянут.", "Возможно, тот же {0} упомянут вновь.", False),
        ("{0} родился 02.01.1900 в селе Сосны.", "{0} родился 02.01.1900 в селе Липки.", False),
        ("{0} родился 02.01.1900.", "{0} родился 03.01.1900.", False),
    ],
)
def test_document_identity_evidence_and_resume(first, second, merged):
    frozen = sample((first + "\n\n" + second + " {0} — отец {2}.").format(*FAMILY))

    def generate(body):
        text = body["messages"][0]["content"].removeprefix(PROMPT)
        date = ("1900-01-03" if "03.01" in text else "1900-01-02") if "родился" in text else None
        place = next((v for v in ("Сосны", "Липки") if v in text), None)
        if FAMILY[2] in text:
            return completion(
                reply((8, FAMILY[0], date, place), (1, FAMILY[2], None, None), parents=[(1, 8)])
            )
        return completion(reply((1, FAMILY[0], date, place)))

    provider, calls = extractor(
        generate,
        context_tokens=900,
        max_tokens=650,
        tokenize=lambda prompt: 800 if "\n\n" in prompt.removeprefix(PROMPT) else 32,
    )
    result = provider.extract(frozen)
    assert len(result.mentions) == 3 - int(merged)
    assert result.diagnostics.duplicates == int(merged)
    assert sum(len(r.mentions) for r in result.reviews) == int(merged)
    context = context_from_extraction(result)
    (link,) = extract_direct_evidence(context).proposals
    assert (link.subject.mention_id == result.mentions[0].id) == merged
    provider.resume_from = ExtractionResult.model_validate_json(result.model_dump_json())
    resumed = provider.extract(frozen)
    assert resumed.reviews == result.reviews and resumed.facts == result.facts and len(calls) == 2


@pytest.mark.parametrize("duplicate_index", [False, True])
def test_review_batch_validates_each_local_citation_and_id(duplicate_index):
    record = "Служебное примечание. " + " ".join(
        f"{n} родился {i} июля 1900 года." for i, n in enumerate(FAMILY[:3], 1)
    )

    def generate(body):
        if body["model"] != "review":
            return completion(
                reply(*[(i, n, "1900-07-18", None) for i, n in enumerate(FAMILY[:3], 1)])
            )
        items = json.loads(body["messages"][-1]["content"].removesuffix("/no_think").strip())[
            "items"
        ]
        assert len(items) == 3 and body["max_tokens"] <= 384
        decisions = []
        for i, item in enumerate(items):
            assert "примечание" not in item["text"] and item["text"].count("родился") == 1
            quote = f"{i + 1} июля 1900 года"
            decisions.append(
                dict(
                    index=0 if duplicate_index else i,
                    text=quote if i != 1 else "выдумка",
                    start=item["text"].index(quote),
                )
            )
        return completion({"decisions": decisions[::-1]})

    runtime, calls = extractor(generate, review_max_calls=1, reviewer=ModelProfile(model="review"))
    result = runtime.extract(sample(record))
    assert len(calls) == 2 and result.diagnostics.review_calls == 1
    assert [f.value.value for f in result.facts] == (
        [] if duplicate_index else ["1900-07-01", "1900-07-03"]
    )
    assert result.reviews[0].status == "partial"
    assert result.reviews[0].semantic_window.checked == ([] if duplicate_index else [0, 2])
    assert result.reviews[0].termination_reason == (
        "review_invalid_indices" if duplicate_index else "review_invalid_citation"
    )


def test_explicit_namesake_with_the_same_birthday_is_separate():
    text = f"{FAMILY[0]} родился 2 мая 1900 года.\n\nДругой {FAMILY[0]} родился 2 мая 1900 года."
    provider, _ = extractor(
        lambda _: completion(reply((1, FAMILY[0], "1900-05-02", None))),
        context_tokens=900,
        max_tokens=650,
        tokenize=lambda prompt: 800 if prompt.count(FAMILY[0]) > 1 else 32,
    )
    result = provider.extract(sample(text))
    assert len(result.mentions) == len(result.facts) == 2 and not result.diagnostics.duplicates


def test_standard_route_diagnostics(monkeypatch):
    from types import SimpleNamespace

    from genealogy_extraction.core import NLPDiagnostics

    monkeypatch.setattr(
        QwenExtractor,
        "extract",
        lambda *_: SimpleNamespace(limitations=[], diagnostics=NLPDiagnostics()),
    )
    runtime, _ = extractor(lambda _: pytest.fail("Unexpected Semantic call"))
    result = runtime.extract(sample("В 1912 году умер Иван."))
    assert result.diagnostics.effective_mode == "standard"
    assert result.diagnostics.fallback_reason == "unsupported_predicate"


def test_marriage_denial_blocks_previously_asserted_date():
    first, second = FAMILY[:2]
    text = f"{first} и {second} поженились 17 марта 1922 года. Опровергнута запись, что {first} и {second} поженились."
    provider, calls = extractor(lambda _: completion(family_reply()), review_max_calls=2)
    result = provider.extract(sample(text))
    assert not result.facts and len(calls) == 1
    assert sum(d["reason"] == "explicit_denial" for d in result.diagnostics.semantic_decisions) == 2


def test_batch_resume_keeps_related_sentences_and_skips_primary():
    a, b, c, _ = FAMILY
    text = f"Супруги — {a} и {b}. Дата брака — 17 марта 1922 года. Запись закрыта. {c} родилась 7 июля 1923 года."
    answer = reply(
        (1, a, None, None),
        (2, b, None, None),
        (3, c, "1923-07-08", None),
        marriages=[(1, 2, "1922-03-16")],
    )
    attempts = []

    def generate(body):
        if body["model"] != "review":
            return completion(answer)
        items = json.loads(body["messages"][-1]["content"].removesuffix("/no_think").strip())[
            "items"
        ]
        attempts.append(items)
        if len(attempts) == 1:
            return httpx.Response(503)
        assert all("закрыта" not in item["text"] for item in items)
        assert items[1]["text"] == text[: text.index(" Запись")]
        return completion(
            {
                "decisions": [
                    dict(index=i, text=value, start=items[i]["text"].index(value))
                    for i, value in enumerate(("7 июля 1923 года", "17 марта 1922 года"))
                ]
            }
        )

    runtime, calls = extractor(generate, review_max_calls=1, reviewer=ModelProfile(model="review"))
    saved = runtime.extract(sample(text))
    assert saved.reviews[0].semantic_window.phase == "review_pending"
    runtime.resume_from = ExtractionResult.model_validate_json(saved.model_dump_json())
    result = runtime.extract(sample(text))
    assert len(calls) == 3 and attempts[0] == attempts[1]
    assert result.reviews[0].semantic_window.corrected == [0, 1]
    assert not result.diagnostics.reason_counts
    (proposal,) = extract_direct_evidence(context_from_extraction(result)).proposals
    assert proposal.relationship.date.value == "1922-03-17"


def test_repeated_birth_does_not_override_disjoint_parent_pairs():
    child = FAMILY[2]
    adults = [FAMILY[:2], ("Максим Петрович Грачев", "Вера Львовна Грачева")]

    def paragraph(pair):
        return f"Родители: {pair[0]} и {pair[1]}. Их дочь {child} родилась 1 мая 1900 года."

    def generate(body):
        a, b = next(pair for pair in adults if pair[0] in body["messages"][0]["content"])
        return completion(
            reply(
                (1, child, "1900-05-01", None),
                (2, a, None, None),
                (3, b, None, None),
                parents=[(1, 2), (1, 3)],
            )
        )

    runtime, _ = extractor(
        generate,
        context_tokens=900,
        max_tokens=650,
        tokenize=lambda prompt: 800 if prompt.count(child) > 1 else 32,
    )
    result = runtime.extract(sample("\n\n".join(map(paragraph, adults))))
    assert len(result.mentions) == 6
    assert len(extract_direct_evidence(context_from_extraction(result)).proposals) == 4


def separate_records(answer):
    return extractor(
        lambda body: completion(answer(body["messages"][0]["content"].removeprefix(PROMPT))),
        context_tokens=900,
        max_tokens=650,
        tokenize=lambda prompt: 800 if "\n\n" in prompt.removeprefix(PROMPT).strip() else 32,
    )


@pytest.mark.parametrize(
    "record",
    [
        "{birth} Это другой человек, не тот, что указан в первой записи.",
        "В этой записи речь идёт о другом человеке. {birth}",
        "{birth} Это полный тёзка первого.",
        "{birth} Это не один и тот же человек.",
        "{birth} Эти записи относятся к разным людям.",
        "Тот же {birth} Это другой человек.",
    ],
)
def test_distinction_overrides_identical_birth_and_name(record):
    name = "Тимур Данилович Лапин"
    birth = f"{name} родился 2 мая 1900 года."
    runtime, calls = separate_records(lambda _: reply((1, name, "1900-05-02", None)))
    result = runtime.extract(sample(birth + "\n\n" + record.format(birth=birth)))
    assert len(calls) == len(result.mentions) == len(result.facts) == 2
    assert {f.subject_id for f in result.facts} == {m.id for m in result.mentions}
    assert result.diagnostics.duplicates == 0


@pytest.mark.parametrize("marker", [0, 1, 2, None])
def test_three_windows_cannot_bridge_distinct_namesakes(marker):
    name = "Наталья Игнатьевна Скворцова"
    birth = f"{name} родилась 2 марта 1895 года."
    records = [birth + (" Это другая женщина." if i == marker else "") for i in range(3)]
    runtime, calls = separate_records(lambda _: reply((3, name, "1895-03-02", None)))
    frozen = sample("\n\n".join(records))
    checkpoints = []
    runtime.checkpoint_observer = checkpoints.append
    result = runtime.extract(frozen)
    assert len(result.mentions) == (1 if marker is None else 3)
    assert len(result.mentions) + sum(len(r.mentions) for r in result.reviews) == 3
    if marker == 2:
        # The first two records had been reconciled when the third reply was pending.
        interim = next(
            r for r in checkpoints if len(r.reviews) == 2 and r.diagnostics.duplicates == 1
        )
        runtime.resume_from = ExtractionResult.model_validate_json(interim.model_dump_json())
        resumed = runtime.extract(frozen)
        assert resumed.mentions == result.mentions and resumed.facts == result.facts
        assert len(calls) == 4


def test_distinction_does_not_discard_repeats_with_a_different_birth_date():
    name = "Марта Степановна Березина"
    early = f"{name} родилась 7 января 1871 года."
    late = f"{name} родилась 7 января 1901 года."
    records = [early, late, early, late + " Это другая женщина."]
    runtime, calls = separate_records(
        lambda text: reply((1, name, "1871-01-07" if "1871" in text else "1901-01-07", None))
    )
    result = runtime.extract(sample("\n\n".join(records)))
    assert len(calls) == 4 and len(result.mentions) == 3 and result.diagnostics.duplicates == 1
    assert sorted(f.value.value for f in result.facts) == ["1871-01-07", "1901-01-07", "1901-01-07"]


@pytest.mark.parametrize(
    "second",
    [
        "Речь идёт о другом человеке. {birth} {father} — отец {child}.",
        "{birth} Это другой человек. {father} — отец {child}.",
        "{birth} {father} — отец {child}. Уточнение: это другой человек.",
    ],
)
def test_namesake_families_keep_their_own_children_and_evidence(second):
    name = "Денис Матвеевич Зимин"
    children = ["Артём Денисович Зимин", "Варвара Денисовна Зимина"]
    birth = f"{name} родился 12 апреля 1870 года."
    text = f"{birth} {name} — отец {children[0]}.\n\n" + second.format(
        birth=birth, father=name, child=children[1]
    )

    def answer(record):
        child = next(c for c in children if c in record)
        return reply((1, name, "1870-04-12", None), (2, child, None, None), parents=[(2, 1)])

    runtime, _ = separate_records(answer)
    result = runtime.extract(sample(text))
    assert len(result.mentions) == 4
    context = context_from_extraction(result)
    proposals = extract_direct_evidence(context).proposals
    assert len(proposals) == 2
    spans = {s.entity_id: s for s in result.spans}
    for proposal in proposals:
        assert proposal.relationship.kind == "parent" and proposal.status == "proposed"
        father = spans[proposal.subject.mention_id]
        child = spans[proposal.object.mention_id]
        assert text[father.start : father.end] == name
        assert text[child.start : child.end] in children
        assert (father.start < text.index("\n\n")) == (child.start < text.index("\n\n"))
        assert all(ref.quote == text[ref.start : ref.end] for ref in proposal.source_refs)


def test_v1_projection_preserves_ids_and_rechecks_original_evidence():
    # Saved by the v1 extractor at c6b2b35, without diagnostics or default fields.
    data = json.loads(
        (Path(__file__).parent / "fixtures/semantic-v1-artifact.json").read_text(encoding="utf-8")
    )
    parsed = ExtractionResult.model_validate(data)
    assert parsed.model_dump(mode="json", exclude_defaults=True, exclude_none=True) == data
    context = context_from_extraction(data)
    proposals = extract_direct_evidence(context).proposals
    assert sorted(p.relationship.kind for p in proposals) == ["parent", "parent", "spouse"]
    assert all(p.status == "proposed" for p in proposals)
    ids = [m.id for m in parsed.mentions]
    assert {p.subject.mention_id for p in proposals if p.relationship.kind == "parent"} == set(
        ids[1:]
    )
    assert {p.object.mention_id for p in proposals if p.relationship.kind == "parent"} == {ids[0]}
    tampered = next(f for f in data["facts"] if f["predicate"] == "parent")
    tampered["depends_on_ids"][-1] = ids[2] if tampered["depends_on_ids"][-1] == ids[1] else ids[1]
    changed = context_from_extraction(data)
    assert len(extract_direct_evidence(changed).proposals) == 2
    data["reviews"] = []
    assert not extract_direct_evidence(context_from_extraction(data)).proposals


@pytest.mark.parametrize(
    "note, index",
    [("В следующей записи другой человек.", 1), ("Вторая запись о другом человеке.", 2)],
)
def test_distinction_in_a_separate_editorial_paragraph(note, index):
    name = "Ирина Макаровна Шубина"
    birth = f"{name} родилась 3 мая 1881 года."
    records = [birth, birth]
    records.insert(index, note)
    runtime, _ = separate_records(
        lambda text: reply((1, name, "1881-05-03", None)) if name in text else reply()
    )
    result = runtime.extract(sample("\n\n".join(records)))
    assert len(result.mentions) == len(result.facts) == 2
    assert result.diagnostics.duplicates == 0
