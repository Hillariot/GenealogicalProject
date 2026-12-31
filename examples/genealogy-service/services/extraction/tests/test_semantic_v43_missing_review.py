"""Invented source statements and scripted transport; not a model-quality benchmark."""

from collections import Counter

import httpx
import pytest
from genealogy_extraction import compatibility
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_resume import ContinueSemantic
from test_semantic import completion, sample
from test_semantic_coverage import published
from test_semantic_resume import Memory
from test_semantic_scheduler import config, runtime
from test_semantic_v42 import packet

FAMILY = (
    "Григорий Антонович Мельников и Валентина Павловна Артамонова поженились. "
    "Их дети: Софья Григорьевна Мельникова и Алексей Григорьевич Мельников."
)
LIFE = (
    "Николай Тимофеевич Гаврилов родился 19 июня 1883 года в Костроме. "
    "Он умер 2 февраля 1950 года в Рязани."
)
DENIAL = "Артём Семёнович Панов не был отцом Ксении Артёмовны Пановой."
LARGE_FAMILY = FAMILY.removesuffix(".") + " и Елизавета Григорьевна Мельникова."
ORDINARY_NEGATION = FAMILY + " Григорий Антонович Мельников не служил в армии."


def execute(tmp_path, text, *, version, scenario, review=10, max_calls=32, focus="complete"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = config(tmp_path / "ledger", 1, max_calls=max_calls)
    ledger = Memory(cfg)
    packets = []
    slot_checks = []

    def slots():
        slot_checks.append(True)
        return False

    def answer(_, body):
        data = packet(body)
        is_review = "Независимо перепроверь" in body["messages"][0]["content"]
        discover = "additional_facts" in body["response_format"]["schema"]["properties"]
        keys = list(data["candidates"])
        packets.append((is_review, keys, data))
        response = dict(confirmed=keys)
        if discover:
            response["additional_facts"] = []
        if scenario == "primary_mixed" and not is_review and not discover:
            previous = [p for p in packets[:-1] if not p[0] and p[1]]
            if not previous:
                assert len(keys) >= 3
                response = dict(confirmed=keys[:-2], rejected=[keys[-2]])
        if is_review:
            previous = [p for p in packets[:-1] if p[0]]
            if not previous and scenario not in {"complete", "primary_mixed"}:
                assert len(keys) >= 3
                if scenario == "mixed":
                    # One valid sibling and an explicit denial. The remaining
                    # candidate IDs are absent, not uncertain/rejected.
                    response = dict(confirmed=keys[:-2], rejected=[keys[-2]])
                elif scenario == "all_missing":
                    response = {}
                elif scenario == "conflict":
                    response = dict(confirmed=[keys[0]], rejected=[keys[0]])
                elif scenario == "large":
                    response = dict(confirmed=[keys[0]])
                elif scenario == "duplicate":
                    response = dict(confirmed=[keys[0], keys[0]])
                elif scenario == "denied":
                    response = dict(rejected=keys)
            elif previous and scenario == "mixed":
                if focus == "missing":
                    response = {}
                elif focus == "truncated":
                    return completion("{", "length")
                elif focus == "duplicate":
                    response = dict(confirmed=[keys[0], keys[0]])
                elif focus == "rejected":
                    response = dict(rejected=keys)
                elif focus == "wrong_id":
                    response = dict(confirmed=[previous[0][1][-2]])
                elif focus == "timeout" and len(previous) == 1:
                    raise httpx.ReadTimeout("synthetic read interruption")
        return completion(response)

    def process():
        worker = runtime(cfg, answer, review=review, tokenize=lambda _: 120, slots=slots)
        worker.client.settings = worker.client.settings.model_copy(
            update={"semantic_version": version}
        )
        worker.semantic_store = ledger
        return worker.extract(sample(text))

    continued = 0
    for _ in range(10):
        try:
            result = process()
            break
        except ContinueSemantic:
            continued += 1
    else:
        pytest.fail("No completion")
    if scenario == "mixed" and (max_calls == 3 or review == 1):
        assert continued >= 1
    if focus == "timeout":
        assert slot_checks
    before = len(packets)
    replayed = process()
    assert len(packets) == before
    assert replayed.facts == result.facts
    return result, packets


@pytest.mark.parametrize("max_calls", [3, 32])
def test_missing_reviewer_vote_has_bounded_second_read(tmp_path, max_calls):
    result, packets = execute(
        tmp_path, FAMILY, version="4.3", scenario="mixed", max_calls=max_calls
    )
    review_packets = [keys for reviewing, keys, _ in packets if reviewing]
    assert len(review_packets) == 2
    assert len(review_packets[1]) == 1
    assert review_packets[1] == review_packets[0][-1:]
    # Explicit rejection remains rejected; every other accepted relation
    # requires the independent review and its original source span.
    assert len(result.facts) == len(review_packets[0]) - 1
    state = result.reviews[0].semantic_window
    assert len(state.v4_relation_reviews) == len(result.facts)
    assert all(f.source_refs[0].quote in FAMILY for f in result.facts)
    assert set(rebuild(result.request, [state])[1]) == {f.id for f in result.facts}
    assert result.diagnostics.semantic_stages["semantic_43"]["focused_review"] == 1


@pytest.mark.parametrize("scenario", ["all_missing", "conflict", "duplicate"])
def test_no_focused_retry_when_initial_review_has_no_good_siblings(tmp_path, scenario):
    result, packets = execute(tmp_path, FAMILY, version="4.3", scenario=scenario)
    assert len([p for p in packets if p[0]]) == 1
    assert not result.facts


def test_complete_reviews_no_extra_generations_and_life_negation_controls(tmp_path):
    for i, text in enumerate((FAMILY, LIFE, DENIAL, ORDINARY_NEGATION)):
        counts = {}
        for version in ("4.2", "4.3"):
            folder = tmp_path / f"{i}-{version}"
            result, packets = execute(folder, text, version=version, scenario="complete")
            counts[version] = Counter(published(result))
            if version == "4.3":
                assert (
                    result.diagnostics.semantic_stages["semantic_43"].get("focused_review", 0) == 0
                )
            assert all(f.source_refs[0].quote in text for f in result.facts)
        assert counts["4.2"] == counts["4.3"]
        if text == DENIAL:
            assert not counts["4.3"]
        elif text == LIFE:
            assert len(counts["4.3"]) >= 2
        else:
            assert len(counts["4.3"]) == 5


def test_missing_primary_hint_is_read_once_then_independently_reviewed(tmp_path):
    result, packets = execute(tmp_path, FAMILY, version="4.3", scenario="primary_mixed")
    hints = [keys for reviewing, keys, _ in packets if not reviewing and keys]
    reviews = [keys for reviewing, keys, _ in packets if reviewing]
    assert len(hints) == 2 and hints[1] == hints[0][-1:]
    assert len(reviews) == 1
    assert set(reviews[0]) == set(hints[0]) - {hints[0][-2]}
    assert len(result.facts) == len(hints[0]) - 1
    assert len(result.reviews[0].semantic_window.v4_relation_reviews) == len(result.facts)
    assert result.diagnostics.semantic_stages["semantic_43"]["focused_hint"] == 1


def test_large_omission_does_not_create_unbounded_focused_calls(tmp_path):
    result, packets = execute(tmp_path, LARGE_FAMILY, version="4.3", scenario="large")
    reviews = [keys for reviewing, keys, _ in packets if reviewing]
    assert len(reviews) == 1 and len(reviews[0]) > 5
    assert len(result.facts) == 1


@pytest.mark.parametrize("focus", ["missing", "truncated", "duplicate", "rejected", "wrong_id"])
def test_failed_focused_read_never_reopens_confirmed_or_denied_ids(tmp_path, focus):
    result, packets = execute(tmp_path, FAMILY, version="4.3", scenario="mixed", focus=focus)
    reviews = [keys for reviewing, keys, _ in packets if reviewing]
    assert len(reviews) == 2 and reviews[1] == reviews[0][-1:]
    assert len(result.facts) == len(reviews[0]) - 2
    assert len(result.reviews[0].semantic_window.v4_relation_reviews) == len(result.facts)


def test_failed_focused_read_timeout_keeps_completed_decisions(tmp_path):
    result, packets = execute(tmp_path, FAMILY, version="4.3", scenario="mixed", focus="timeout")
    reviews = [keys for reviewing, keys, _ in packets if reviewing]
    # The durable retry policy may only retry the same unresolved physical
    # operation after slot-idle confirmation, not reissue the first batch.
    assert len(reviews) == 3
    assert all(keys == reviews[0][-1:] for keys in reviews[1:])
    assert len(result.facts) == len(reviews[0]) - 1


def test_reviewer_budget_not_relaxed(tmp_path):
    result, packets = execute(tmp_path, FAMILY, version="4.3", scenario="mixed", review=1)
    reviews = [keys for reviewing, keys, _ in packets if reviewing]
    assert len(reviews) == 2 and reviews[1] == reviews[0][-1:]
    assert len(result.facts) == len(reviews[0]) - 1


def test_previous_candidate_fingerprint_cannot_reuse_old_reviewer_decisions(tmp_path, monkeypatch):
    # The LF implementation digest from baseline commit 04c5177. The source
    # hash changes on this patch, and no new cross-policy compatibility is added.
    old = "756df3a7a05b91137cbfb4b41cba3173a8ea43463f98bf881a2bcbc0191094ff"
    assert compatibility.runtime_implementation_digest() != old
    with monkeypatch.context() as patch:
        patch.setattr(compatibility, "runtime_implementation_digest", lambda: old)
        previous, packets = execute(tmp_path, FAMILY, version="4.3", scenario="denied")
        assert not previous.facts and len(packets) == 3
    current, packets = execute(tmp_path, FAMILY, version="4.3", scenario="complete")
    assert len(current.facts) == 5 and len(packets) == 3
