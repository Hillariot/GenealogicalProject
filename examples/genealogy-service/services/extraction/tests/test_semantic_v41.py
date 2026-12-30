"""Neural decisions run through the production scheduler with isolated HTTP fakes."""

import json
from collections import Counter

import httpx
import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_resume import ContinueSemantic
from genealogy_extraction.semantic_v4 import analyze
from genealogy_extraction.semantic_v41 import catalog, checked_extra, enabled
from test_semantic import completion, sample
from test_semantic_resume import Memory
from test_semantic_scheduler import BIRTH, config, runtime

WEDDING = "Иван Семёнович Прозоров и Анна Ильинична Котова поженились 5 июня 1910 года."
DAD = "Борис Павлович Сидоров приходится папой Алёне Борисовне Ждановой."


def run(
    tmp_path, text, replies, *, calls=None, n=1, review=8, version="4.1", store=None, **options
):
    cfg = config(tmp_path / "db", n, **options)

    def answer(host, body):
        msgs = body["messages"]
        if calls is not None:
            calls.append((host, msgs))
        reply = replies.pop(0)
        if isinstance(reply, int):
            return httpx.Response(reply)
        return completion(reply)

    engine = runtime(cfg, answer, review=review, tokenize=lambda _: 100)
    engine.client.settings = engine.client.settings.model_copy(update={"semantic_version": version})
    engine.semantic_store = store or Memory(cfg)
    return engine.extract(sample(text))


def test_opt_in_and_explicit_rejection(tmp_path, monkeypatch):
    cfg = type("Settings", (), {"semantic_version": "4.0"})
    monkeypatch.delenv("GP_SEMANTIC_41", raising=False)
    assert not enabled(cfg)
    monkeypatch.setenv("GP_SEMANTIC_41", "1")
    calls = []
    r = run(
        tmp_path, WEDDING, [dict(confirmed=["F1"], rejected=["F2"])], calls=calls, version="4.0"
    )
    assert [f.predicate for f in r.facts] == ["spouse"]
    assert len(calls) == 1
    assert r.diagnostics.semantic_stages["semantic_41"]["rejected"] == 1
    assert r.reviews[0].semantic_window.v4_revision == 5


def test_bad_row_and_unknown_id_keep_valid_siblings(tmp_path):
    r = run(
        tmp_path,
        WEDDING,
        [dict(confirmed=["F1", {}, 42, "F90"], additional_facts=[42]), dict(confirmed=["F2"])],
    )
    assert len(r.facts) == 2
    c = r.diagnostics.semantic_stages["semantic_41"]
    assert c["reference"] == 3 and c["shape"] and c["repaired"] == 1


@pytest.mark.parametrize(
    "reply",
    ['{"confirmed":["F1"],', dict(confirmed=["F1"], rejected=["F1"]), dict(uncertain=["F1"]), {}],
)
def test_one_bounded_recheck(tmp_path, reply):
    calls = []
    r = run(tmp_path, BIRTH, [reply, {}], calls=calls)
    assert not r.facts and len(calls) == 2
    assert r.reviews[0].semantic_window.v4_review
    assert r.diagnostics.semantic_stages["semantic_41"]["uncertain"] == 1


def test_zero_reviewer_budget_is_not_permission(tmp_path):
    r = run(tmp_path, BIRTH, [{}], review=0)
    assert not r.facts and r.reviews[0].semantic_window.v4_review


def test_non_template_relation_independently_reviewed_and_rebuilt(tmp_path):
    rec = analyze(DAD, 4)[0]
    assert not catalog(rec, 0, len(DAD))
    r = run(
        tmp_path,
        DAD,
        [dict(additional_facts=[["parent", "P01", "P02", None, DAD]]), dict(confirmed=["A1"])],
    )
    assert len(r.facts) == 1 and r.facts[0].predicate == "parent"
    assert r.facts[0].source_refs[0].quote == DAD
    state = r.reviews[0].semantic_window
    assert state.v4_counts["new_evidence"] == 1
    assert set(rebuild(r.request, [state])[1]) == {r.facts[0].id}
    state.v4_evidence[0] = ("parent", "P01", "P02", None, 0, 10)
    with pytest.raises(ValueError):
        rebuild(r.request, [state])


@pytest.mark.parametrize(
    "row",
    [
        ["parent", "P01", "P01", None, DAD],
        ["parent", "P01", "P03", None, DAD],
        ["parent", "P01", "P02", None, "папой"],
        ["parent", "P01", "P02", None, "Ложная цитата"],
        ["birth_date", "P01", None, "1912-01-01", DAD],
        ["spouse", "P01", "P02", None, DAD],
    ],
)
def test_unsupported_claims(tmp_path, row):
    r = run(tmp_path, DAD, [dict(additional_facts=[row])])
    assert not r.facts
    assert r.reviews[0].semantic_window.v4_review


def test_ledger_resume_between_primary_and_second_pass(tmp_path):
    calls = []
    answers = [dict(uncertain=["F1"]), dict(confirmed=["F1"])]
    with pytest.raises(ContinueSemantic):
        run(tmp_path, BIRTH, answers, calls=calls, max_calls=1)
    r = run(tmp_path, BIRTH, answers, calls=calls, max_calls=1)
    assert len(calls) == 2 and len(r.facts) == 1
    assert r.diagnostics.semantic_stages["semantic_41"]["generation_calls"] == 2
    assert r.diagnostics.semantic_stages["semantic_41"]["restored"] == 1
    again = run(tmp_path, BIRTH, answers, calls=calls, max_calls=1)
    assert again.facts == r.facts and len(calls) == 2


def test_alternate_host_after_unavailable(tmp_path):
    calls = []
    r = run(tmp_path, BIRTH, [503, dict(confirmed=["F1"])], n=2, calls=calls, retries=1)
    assert len(r.facts) == 1 and len({host for host, _ in calls}) == 2


def test_old_durable_key_remains_on_original_layout(tmp_path):
    class Previous(Memory):
        def open(self, key, compatible_keys=()):
            return super().open(compatible_keys[0])

    r = run(tmp_path, BIRTH, [{"rows": []}], store=Previous(config(tmp_path / "db", 1)))
    assert len(r.facts) == 1 and r.reviews[0].semantic_window.v4_revision == 3


def test_repeated_families_and_adoption(tmp_path):
    text = WEDDING + "\n\nМария Ивановна Верова удочерила Аллу Ивановну Соколову."
    r = run(tmp_path, text, [dict(confirmed=["F1", "F2"]), dict(confirmed=["F1"])])
    assert Counter(f.predicate for f in r.facts) == {
        "spouse": 1,
        "marriage_date": 1,
        "adoptive_parent": 1,
    }


def test_rejected_non_template_negative_and_missing_evidence():
    for phrase in ("родство не установлено", "неизвестно, в браке ли они"):
        text = f"Иван Игоревич Липин и Мария Львовна Галкина, {phrase}."
        rec = analyze(text, 4)[0]
        assert (
            checked_extra(
                text, rec, 0, len(text), ("no_marriage", "P01", "P02", None, 0, len(text))
            )
            is None
        )


def test_inverted_chronology(tmp_path):
    text = "Фёдор Никитич Сомов родился 1 июля 1900 года и умер 2 сентября 1899 года."
    r = run(
        tmp_path,
        text,
        [
            dict(
                confirmed=["F1"], additional_facts=[["death_date", "P01", None, "1899-09-02", text]]
            ),
            dict(confirmed=["A2"]),
        ],
    )
    assert not r.facts
    assert "date_conflict" in r.reviews[0].semantic_window.v4_counts


def test_pinned_batch_even_after_flag_disabled(tmp_path, monkeypatch):
    class Keys(Memory):
        def open(self, key, compatible_keys=()):
            return super().open(getattr(self, "key", key))

    db = Keys(config(tmp_path / "db", 1))
    monkeypatch.setenv("GP_SEMANTIC_41", "1")
    before = run(tmp_path, BIRTH, [dict(confirmed=["F1"])], store=db, version="4.0")
    monkeypatch.delenv("GP_SEMANTIC_41")
    after = run(tmp_path, BIRTH, [], store=db, version="4.0")
    assert before.facts == after.facts and after.reviews[0].semantic_window.v4_revision == 5


def test_token_cap_preserves_votes(tmp_path):
    responses = [dict(uncertain=["F1"]), dict(confirmed=["F1"])]
    with pytest.raises(ContinueSemantic):
        run(tmp_path, BIRTH, responses, max_tokens=2200)
    result = run(tmp_path, BIRTH, responses, max_tokens=2200)
    assert (
        len(result.facts) == 1
        and result.diagnostics.semantic_stages["semantic_41"]["restored"] == 1
    )


def test_refuse_opposite_parent_edges_even_after_positive_votes(tmp_path):
    text = DAD
    claims = [["parent", "P01", "P02", None, text], ["parent", "P02", "P01", None, text]]
    result = run(tmp_path, text, [dict(additional_facts=claims), dict(confirmed=["A1", "A2"])])
    assert not result.facts
    assert result.diagnostics.semantic_stages["semantic_41"]["unresolved_conflicts"] == 2


def test_non_template_negative_is_recorded_separately(tmp_path):
    text = "Борис Павлович Сидоров вовсе не приходится папой Алёне Борисовне Ждановой."
    row = ["no_parent", "P01", "P02", None, text]
    assert checked_extra(text, analyze(text, 4)[0], 0, len(text), (*row[:4], 0, len(text)))
    r = run(tmp_path, text, [dict(rejected=["F1"], additional_facts=[row]), dict(confirmed=["A2"])])
    assert not r.facts
    assert r.reviews[0].semantic_window.v4_evidence[0][0] == "no_parent"


def test_repeated_families_names_and_archival_dates(tmp_path, monkeypatch):
    from pathlib import Path

    from genealogy_extraction.qwen import QwenSettings

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v41 import run_case, simulator, validate

    cases = json.loads(
        (Path(__file__).parent / "fixtures/v41_blind.json").read_text(encoding="utf-8")
    )
    for i, case in enumerate(cases):
        validate(case)
        cfg = config(tmp_path / f"db-{i}", 2)
        stats = run_case(case, QwenSettings(semantic_version="4.1", semantic_pool=cfg), simulator())
        assert not stats["quotes_invalid"] and not stats["homonym_merges"]
        assert stats["complete"] and stats["replay_ok"]
        assert stats["all"]["fp"] == stats["all"]["fn"] == 0


def test_surname_changes_without_person_specific_rules(tmp_path):
    text = "Наталья Игнатьевна Хохлова и Семён Петрович Грачев поженились. После замужества она стала Грачевой."
    r = run(tmp_path, text, [dict(confirmed=["F1", "F2"])])
    assert ("married_surname", "Грачева") in {(f.predicate, f.value.value) for f in r.facts}


def test_semantic_pair_without_expected_lexical_template(tmp_path):
    text = "Константин Борисович Степанов и Елена Олеговна Ромашина связали себя узами Гименея."
    assert not catalog(analyze(text, 4)[0], 0, len(text))
    row = ["spouse", "P01", "P02", None, text]
    r = run(tmp_path, text, [dict(additional_facts=[row]), dict(confirmed=["A1"])])
    assert len(r.facts) == 1 and r.facts[0].predicate == "spouse"


def test_invalid_packet_cannot_be_replayed(tmp_path):
    db = Memory(config(tmp_path / "db", 1, max_calls=1))
    with pytest.raises(ContinueSemantic):
        run(tmp_path, BIRTH, [{}], max_calls=1, store=db)

    def tamper(s):
        for row in s["rows"].values():
            if "specialty" in row:
                row["packet"] = "tampered"

    db.update(db.key, tamper)
    with pytest.raises(ValueError, match="Batch input changed"):
        run(tmp_path, BIRTH, [], max_calls=1, store=db)


def test_two_names_alone_are_not_relationship_evidence(tmp_path):
    text = "Константин Борисович Степанов и Елена Олеговна Ромашина."
    rows = [[kind, "P01", "P02", None, text] for kind in ("spouse", "parent")]
    result = run(tmp_path, text, [dict(additional_facts=rows)])
    assert not result.facts
    assert result.diagnostics.semantic_stages["semantic_41"]["unsupported"] == 2


def test_speed_and_evidence_are_mandatory(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v41 import DATES, RELATIONS, VALUES, metrics, summary

    row = dict(
        scores={k: metrics(1, 0, 0) for k in DATES | RELATIONS | VALUES},
        all=metrics(12, 0, 0),
        seconds=120,
        performance_target_seconds=120,
        complete=True,
        quotes_invalid=0,
        homonym_merges=0,
    )
    assert summary([row])["thresholds_met"]
    for change in (
        dict(seconds=120.1),
        dict(complete=False),
        dict(quotes_invalid=1),
        dict(homonym_merges=1),
        dict(all=metrics(12, 1, 0)),
    ):
        assert not summary([dict(row, **change)])["thresholds_met"]


def test_runtime_counters_cannot_change_continuation(tmp_path):
    from genealogy_extraction.compatibility import semantic_result

    value = run(tmp_path, BIRTH, [dict(confirmed=["F1"])]).model_dump(mode="json")
    before = semantic_result(value)
    state = value["reviews"][0]["semantic_window"]
    state["v4_counts"].update(batch_ms=10, endpoint_1_ms=100, restored=1, prompt_tokens=700)
    assert semantic_result(value) == before
    state["v4_selection"] = []
    assert semantic_result(value) != before


@pytest.mark.parametrize(
    "tail", ["Копию заверили 1 июля 1900 года.", "Родился около 1 июля 1900 года."]
)
def test_do_not_turn_archive_or_approximate_dates_into_certain_births(tail):
    text = "Фёдор Никитич Сомов родился в селе. " + tail
    row = ("birth_date", "P01", None, "1900-07-01", 0, len(text))
    assert checked_extra(text, analyze(text, 4)[0], 0, len(text), row) is None


def test_approximate_cpu_candidate_remains_uncertain(tmp_path):
    text = "Фёдор Никитич Сомов родился около 1 июля 1900 года."
    result = run(tmp_path, text, [dict(confirmed=["F1"])])
    assert not result.facts
    assert result.diagnostics.semantic_stages["semantic_41"]["unsupported_date"] == 1
