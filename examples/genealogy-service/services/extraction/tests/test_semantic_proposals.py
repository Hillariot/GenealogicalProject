"""Integration with actual scheduler, strict wire decoder and stored projections."""

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_v4 import analyze
from test_semantic import completion, sample
from test_semantic_resume import Memory
from test_semantic_scheduler import config, runtime
from test_semantic_v4 import execute

TEXT = "Родители Лидии Яковлевны Тумановой — Яков Ефимович Туманов и Роза Львовна Туманова."
ROWS = [["P02", "P01", "L131"], ["P03", "P01", "L1"]]


def test_novel_parent_without_cpu_alternative(tmp_path):
    rec = analyze(TEXT)[0]
    assert not rec.claims and not rec.alternatives
    (tmp_path / "empty").mkdir()
    empty, _, _ = execute(tmp_path / "empty", TEXT)
    assert not empty.facts
    result, calls, db = execute(tmp_path, TEXT, ROWS)
    assert len(calls) == 1
    assert len(result.facts) == 2 and all(f.predicate == "parent" for f in result.facts)
    assert {f.subject_id for f in result.facts} == {result.mentions[0].id}
    assert result.diagnostics.semantic_stages["model_claims"]["new"] == 2
    assert result.diagnostics.semantic_stages["v4"]["hint_mismatch"] == 1
    assert result.diagnostics.semantic_stages["coverage"]["verified_chars"] == len(TEXT)
    state = result.reviews[0].semantic_window
    _, rebuilt, _ = rebuild(result.request, [state.model_dump(mode="json")])
    assert set(rebuilt) == {f.id for f in result.facts}
    from genealogy_matching.relationships import context_from_extraction, extract_direct_evidence

    assert len(extract_direct_evidence(context_from_extraction(result)).proposals) == 2
    replay, extra, _ = execute(tmp_path, TEXT, db=db)
    assert not extra and replay.facts == result.facts


@pytest.mark.parametrize(
    "pos,bad", [(1, "P01"), (2, "P90"), (3, "invented"), (4, 1), (5, len(TEXT) - 1)]
)
def test_corrupt_evidence(tmp_path, pos, bad):
    result, _, _ = execute(tmp_path, TEXT, ROWS)
    state = result.reviews[0].semantic_window.model_copy(deep=True)
    row = list(state.v4_evidence[0])
    row[pos] = bad
    state.v4_evidence[0] = tuple(row)
    with pytest.raises(ValueError):
        rebuild(result.request, [state])


def test_repair_only_damaged_slot_without_echo(tmp_path):
    cfg = config(tmp_path / "db", 1)
    messages = []

    def respond(host, body):
        assert body["response_format"]["type"] == "json_object"
        messages.append(body["messages"][0]["content"])
        return completion(
            dict(rows=[ROWS[0], ["PRIVATE-BOGUS", "P01"]] if len(messages) == 1 else [ROWS[1]])
        )

    engine = runtime(cfg, respond, review=0)
    engine.client.settings = engine.client.settings.model_copy(update={"semantic_version": "4.0"})
    engine.semantic_store = Memory(cfg)
    result = engine.extract(sample(TEXT))
    assert len(messages) == 2 and "rows.1.0" in messages[1]
    assert "PRIVATE-BOGUS" not in messages[1]
    assert '{"rows":[["P02","P01","L1"]]}' in messages[0]
    assert len(result.facts) == 2
    assert not result.reviews[0].semantic_window.v4_review


@pytest.mark.parametrize(
    "text,rows",
    [
        (TEXT, [["P01", "P02"], ["P02", "P03"]]),
        ("Возможно, " + TEXT, ROWS),
        ("По слухам, " + TEXT, ROWS),
        (
            "Родители Лидии Яковлевны Тумановой не установлены. Свидетели Яков Ефимович Туманов и Роза Львовна Туманова.",
            ROWS,
        ),
    ],
)
def test_unconfirmed_proposal(tmp_path, text, rows):
    result, _, _ = execute(tmp_path, text, rows)
    assert not result.facts


def test_compound_evidence(tmp_path):
    text = "Марина Денисовна Петрова упомянута в книге. Её родная мать — Людмила Ильинична Петрова."
    result, _, _ = execute(tmp_path, text, [["P02", "P01"]])
    assert [f.predicate for f in result.facts] == ["parent"]
    assert result.facts[0].source_refs[0].quote == text


def test_model_event_and_marriage_require_same_role_and_value(tmp_path):
    event = "Нина Георгиевна Осина появилась на свет 7 июля 1910 года."
    result, _, _ = execute(
        tmp_path,
        event,
        [
            ["birth_date", "P01", "1910-07-07"],
            ["death_date", "P01", "1910-07-07"],
            ["birth_date", "P01", "1909-07-07"],
        ],
    )
    assert [f.predicate for f in result.facts] == ["birth_date"]
    text = "Георгий Антонович Осин стал мужем Веры Антоновны Лосевой 15 апреля 1901 года."
    result, _, _ = execute(
        tmp_path, text, [["P02", "P01", "1901-04-15"], ["P01", "P02", "1902-04-15"]]
    )
    assert {f.predicate for f in result.facts} == {"spouse", "marriage_date"}
    assert result.diagnostics.semantic_stages["v4"]["unsupported"] == 1


def test_persisted_output_is_reproved(tmp_path):
    result, _, store = execute(tmp_path, TEXT, ROWS)
    assert result.facts

    def corrupt(db):
        unit = db["rows"]["0"]
        for state in (unit["state"], unit["output"][0]["semantic_window"]):
            state["v4_evidence"][0][2] = "P02"

    store.update(store.key, corrupt)
    with pytest.raises(ValueError):
        execute(tmp_path, TEXT, db=store)


def test_persisted_false_quote_is_rejected(tmp_path):
    _, _, store = execute(tmp_path, TEXT, ROWS)

    def corrupt(db):
        facts = db["rows"]["0"]["output"][2]
        next(iter(facts.values()))[0]["source_refs"][0]["quote"] = "altered"

    store.update(store.key, corrupt)
    with pytest.raises(ValueError):
        execute(tmp_path, TEXT, db=store)


def test_long_record_keeps_context_and_reads_later_proposals(tmp_path):
    cfg = config(tmp_path / "long", 1, window_max_chars=128)
    text = (
        "Василий Никитич Ломов и Дарья Матвеевна Ломова вступили в брак 25 мая 1911 года. "
        "Их общий сын Аркадий Васильевич Ломов родился 13 ноября 1913 года. "
        + "В той же книге есть дополнение. " * 8
        + TEXT
    )
    prompts = []

    def respond(host, body):
        prompts.append(body["messages"][0]["content"])
        return completion(dict(rows=[["P05", "P04"], ["P06", "P04"]]))

    worker = runtime(cfg, respond, review=0)
    worker.client.settings = worker.client.settings.model_copy(update={"semantic_version": "4.0"})
    worker.semantic_store = Memory(cfg)
    result = worker.extract(sample(text))
    assert len(prompts) == 1 and "Ломов" not in prompts[0] and "Туманов" in prompts[0]
    assert len(result.reviews) > 2
    assert sum(f.predicate == "parent" for f in result.facts) == 4
    assert all(f.source_refs[0].quote in text for f in result.facts)
    assert len(rebuild(result.request, [r.semantic_window for r in result.reviews])[1]) == len(
        result.facts
    )
    assert worker.extract(sample(text)).facts == result.facts and len(prompts) == 1


def test_acceptance_resumes_one_cycle_budget_without_repeating(tmp_path, monkeypatch):
    from pathlib import Path
    from time import monotonic

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v4 import PrivateLedger, QwenSettings, one, transport

    cfg = config(tmp_path / "ledger", 1, max_calls=1)
    settings = QwenSettings(semantic_pool=cfg, semantic_version="4.0", review_max_calls=0)
    request = sample(TEXT + "\n\n" + TEXT + "\n\n" + TEXT)
    store = PrivateLedger(cfg, monotonic() + 20)
    cold = one(request, settings, store, transport("simulate", {}), None)
    replay = one(request, settings, store, transport("simulate", {}), None)
    assert cold["cycles"] == 3 and cold["calls"] == cold["reserved_calls"] == 3
    assert cold["covered"] == len(request.text) and cold["verified"] == 0
    assert cold["review"] == 3 and cold["plan_complete"]
    assert replay["calls"] == replay["reserved_calls"] == 0
    assert replay["projection_digest"] == cold["projection_digest"]


def test_diagnostics_separate_raw_duplicates_rejections_and_publication(tmp_path):
    result, calls, db = execute(tmp_path, TEXT, [*ROWS, ROWS[0], ["P01", "P03"], ["P03", "P99"]])
    assert len(calls) == 2
    for attempt in (result, execute(tmp_path, TEXT, db=db)[0]):
        stats = attempt.diagnostics.semantic_stages
        assert stats["cpu_claims"] == {}
        assert stats["published"] == {"parent": 2}
        metrics = stats["model_claims"]
        assert metrics["inputs"] == 10
        assert metrics["duplicate"] == 5
        assert metrics["supported"] == 2
        assert metrics["rejected"] == 3
        assert stats["v4"]["parent_reference"] == 2
        assert stats["v4"]["parent_unsupported"] == 1
        assert stats["v4"]["parent_review_needed"] == 1
        assert stats["coverage"]["verified_chars"] == 0


def test_no_pair_example_with_only_one_mention(tmp_path):
    result, calls, _ = execute(tmp_path, "По слухам, Яков Ефимович Туманов — отец.")
    assert not calls and not result.facts
    assert result.diagnostics.semantic_stages["v4"]["constraint_insufficient_context"] == 1
    assert result.diagnostics.semantic_stages["coverage"]["needs_review"]


def test_acceptance_rejects_correct_totals_with_different_anchor(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v4 import meets_relation_thresholds

    ok = dict(precision=1, recall=1, f1=1, fp=0)
    scores = dict(graph=dict(parents=ok, marriages=ok), by_type=dict(parent=ok, spouse=ok))
    assert meets_relation_thresholds(scores)
    scores["by_type"]["parent"] = dict(precision=0.5, recall=0.5, f1=0.5, fp=1)
    assert not meets_relation_thresholds(scores)


def test_unanswered_second_parent_remains_visible_on_replay(tmp_path):
    result, _, store = execute(tmp_path, TEXT, ROWS[:1])
    restored, calls, _ = execute(tmp_path, TEXT, db=store)
    assert not calls and restored.facts == result.facts
    for report in (result, restored):
        assert len(report.facts) == 1
        stats = report.diagnostics.semantic_stages
        assert stats["v4"]["parent_omitted"] == 1
        assert stats["coverage"]["verified_chars"] == 0
        assert stats["coverage"]["needs_review"] == 1
        assert report.diagnostics.semantic_covered_chars == len(TEXT)
