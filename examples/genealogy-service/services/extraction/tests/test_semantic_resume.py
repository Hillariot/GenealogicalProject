"""Controlled time and deterministic HTTP, without a model server."""

import pytest
from genealogy_extraction.semantic import covered_chars
from genealogy_extraction.semantic_queue import Admission, Store
from genealogy_extraction.semantic_resume import ContinueSemantic
from test_semantic import completion, sample
from test_semantic_scheduler import BIRTH, GOOD, config, runtime


class Memory(Store):
    def seconds_left(self):
        return 880

    def open(self, key, compatible_keys=()):
        self.key = key
        plan, rows = self.update(
            key, lambda state: (state.get("plan"), list(state.get("rows", {}).values()))
        )
        return plan, rows

    def reserve(self, tokens, role):
        pass

    def save(self, rows, plan, progress):
        def write(state):
            if plan:
                state["plan"] = plan
            state.setdefault("rows", {}).update(rows)
            state["progress"] = progress

        self.update(self.key, write)


@pytest.mark.parametrize("field,row", [("parents", [1, 999]), ("marriages", [1, "02", None])])
def test_partial_relation_projection_survives_explicit_retry(tmp_path, field, row):
    from copy import deepcopy

    cfg = config(tmp_path / "store", 1, retries=0)
    request = sample(BIRTH)
    bad = deepcopy(GOOD)
    bad[field] = [row]
    calls = []

    def run(answer, epoch):
        def generate(_, body):
            calls.append(body["messages"][0]["content"])
            return completion(answer)

        worker = runtime(cfg, generate)
        worker.semantic_store = Memory(cfg)
        worker.semantic_store.retry_epoch = epoch
        return worker.extract(request)

    first = run(bad, 0)
    assert len(first.facts) == 1
    assert first.reviews[0].status == "partial"
    assert first.diagnostics.semantic_covered_chars == 0
    assert run(GOOD, 0).facts == first.facts
    assert len(calls) == 1
    second = run({"repairs": [{"path": f"{field}.0", "row": row}]}, 1)
    assert second.facts == first.facts
    assert second.reviews[0].status == "partial"
    assert f"{field}.0" in calls[-1]
    assert GOOD["people"][0][1] in calls[-1]
    assert second.diagnostics.termination_counts["retry_schema_invalid"] == 1
    assert run(GOOD, 1).facts == first.facts
    assert len(calls) == 2
    omitted = run({"repairs": []}, 2)
    assert omitted.facts == first.facts
    assert omitted.reviews[0].status == "partial"
    assert omitted.diagnostics.termination_counts["retry_no_repair"] == 1
    final = run(
        {
            "repairs": [
                {"path": f"{field}.0", "row": [1, 2] if field == "parents" else [1, 2, None]}
            ],
            "people": [[2, "Несуществующий человек", None, None]],
        },
        3,
    )
    assert final.facts == first.facts
    assert final.diagnostics.semantic_covered_chars == 0
    assert final.diagnostics.termination_counts["retry_ungrounded"] == 1
    assert len(calls) == 4


def test_targeted_retry_four_windows_preserves_grounded_facts(tmp_path):
    from test_semantic import FAMILY, PEOPLE, SOURCE, reply
    from test_semantic_scheduler import NAMES

    def padded(text, length):
        return text + " " * (length - len(text) - 2) + "\n\n"

    prefix = [f"{name} родился 1 июля 1900 года." for name in NAMES[:3]]
    text = "".join(padded(s, length) for s, length in zip(prefix, (1300, 1300, 1302), strict=True))
    tail = "17 марта 1922 года {} и {} обвенчались. Их дети: {} и {}.\n\n".format(*FAMILY) + SOURCE
    text += tail + " " * (1281 - len(tail))
    cfg = config(tmp_path / "store", 1, retries=0, window_max_chars=1400)
    first_answer = reply(
        *[[10 * i, name, None, None] for i, name in enumerate(FAMILY, 1)],
        [50, PEOPLE[0], "1860-05-06", None],
        [60, PEOPLE[1], None, None],
        parents=[[30, 999], [40, 999], [30, 20], [40, 20]],
        marriages=[[10, 999, "1922-03-17"], [998, 999, "1880-04-04"]],
    )
    calls = []

    def run(epoch):
        def generate(_, body):
            prompt = body["messages"][0]["content"]
            calls.append(prompt)
            if epoch:
                assert "Сохранённые данные:" in prompt and PEOPLE[0] in prompt
                assert "marriages.0" in prompt
                assert all(
                    path in prompt
                    for path in (
                        "parents.0.1",
                        "parents.1.1",
                        "marriages.0.1",
                        "marriages.1.0",
                        "marriages.1.1",
                    )
                )
                return completion(
                    {
                        "repairs": [
                            {"path": "parents.0", "row": [30, 10]},
                            {"path": "parents.1", "row": [40, 10]},
                            {"path": "marriages.0", "row": [10, 20, "1922-03-17"]},
                            {"path": "marriages.1", "row": [50, 60, "1880-04-04"]},
                        ]
                    }
                )
            if PEOPLE[0] in prompt:
                return completion(first_answer)
            for name in NAMES[:3]:
                if name in prompt:
                    return completion(reply([1, name, "1900-07-01", None]))
            pytest.fail("Unexpected window")

        worker = runtime(cfg, generate, review=0, tokenize=lambda _: 100)
        worker.semantic_store = Memory(cfg)
        worker.semantic_store.retry_epoch = epoch
        return worker.extract(sample(text))

    first = run(0)
    assert len(text) == 5183
    assert len(first.reviews) == 4 and len(calls) == 4
    assert first.diagnostics.semantic_covered_chars == 3902
    assert first.reviews[-1].semantic_window.schema_errors == [
        "parents.0.1",
        "parents.1.1",
        "marriages.0.1",
        "marriages.1.0",
        "marriages.1.1",
    ]
    final = run(1)
    assert len(calls) == 5
    assert final.diagnostics.semantic_stages["checkpoint"]["restored_completed"] == 3
    assert final.diagnostics.semantic_covered_chars == 5183
    assert {f.id: f for f in final.facts} | {f.id: f for f in first.facts} == {
        f.id: f for f in final.facts
    }
    assert sum(f.predicate == "spouse" for f in final.facts) == 2
    assert sum(f.predicate == "parent" for f in final.facts) == 4
    from genealogy_matching.relationships import context_from_extraction, extract_direct_evidence

    assert len(extract_direct_evidence(context_from_extraction(final)).proposals) == 6
    assert run(1).facts == final.facts and len(calls) == 5


def test_targeted_retry_can_add_source_bound_person_but_cannot_erase_confirmed_fact(
    tmp_path, monkeypatch
):
    from genealogy_extraction.semantic_scheduler import Page
    from test_semantic import PEOPLE, SOURCE, reply

    cfg = config(tmp_path / "store", 1, retries=0)
    req = sample(SOURCE)
    bad = reply([1, PEOPLE[0], "1860-05-06", None], marriages=[[1, 999, None]])
    correction = {
        "repairs": [{"path": "marriages.0", "row": [1, 2, "1880-04-04"]}],
        "people": [[2, PEOPLE[1], None, None]],
    }

    def run(answer, epoch):
        provider = runtime(cfg, lambda *_: completion(answer), review=0)
        provider.semantic_store = Memory(cfg)
        provider.semantic_store.retry_epoch = epoch
        return provider.extract(req)

    prior = run(bad, 0)
    assert prior.reviews[0].status == "partial"
    assert not any(f.predicate == "spouse" for f in prior.facts)
    original = Page.project

    def omit(self, w, *args):
        output = original(self, w, *args)
        output[2].pop(next(f.id for f in prior.facts if f.predicate == "birth_date"), None)
        return output

    with monkeypatch.context() as patch:
        patch.setattr(Page, "project", omit)
        denied = run(correction, 1)
    assert denied.facts == prior.facts
    assert denied.reviews[0].status == "partial"
    assert denied.diagnostics.termination_counts["retry_omitted_confirmed"] == 1
    recovered = run(correction, 2)
    assert recovered.reviews[0].status == "completed"
    assert set(f.id for f in prior.facts) <= set(f.id for f in recovered.facts)
    assert any(f.predicate == "spouse" for f in recovered.facts)
    assert recovered.diagnostics.termination_counts["retry_omitted_confirmed"] == 1


def test_targeted_retry_retains_remaining_slots_and_prevents_false_parent(tmp_path):
    from test_semantic import PEOPLE, SOURCE, reply

    cfg = config(tmp_path / "store", 1, retries=0)
    req = sample(SOURCE)
    bad = reply(
        [1, PEOPLE[0], "1860-05-06", None],
        [2, PEOPLE[1], None, None],
        parents=[[1, 999], [2, 999]],
        marriages=[[1, 999, "1880-04-04"]],
    )
    prompts = []

    def run(answer, epoch):
        def generate(_, body):
            prompts.append(body["messages"][0]["content"])
            return completion(answer)

        worker = runtime(cfg, generate, review=0)
        worker.semantic_store = Memory(cfg)
        worker.semantic_store.retry_epoch = epoch
        return worker.extract(req)

    prior = run(bad, 0)
    partial = run(
        {
            "repairs": [
                {"path": "parents.0", "row": [1, 999]},
                {"path": "parents.1", "row": [2, 1]},
                {"path": "marriages.0", "row": [1, 2, "1880-04-04"]},
            ]
        },
        1,
    )
    assert partial.reviews[0].semantic_window.schema_errors == ["parents.0.1", "parents.1.1"]
    assert partial.diagnostics.termination_counts["retry_schema_rows_rejected"] == 1
    assert partial.diagnostics.termination_counts["retry_ungrounded_rows_rejected"] == 1
    assert partial.reviews[0].status == "partial"
    assert {f.id: f for f in partial.facts} | {f.id: f for f in prior.facts} == {
        f.id: f for f in partial.facts
    }
    assert any(f.predicate == "spouse" for f in partial.facts)
    denied = run({"repairs": [{"path": "parents.0", "row": [1, 2]}]}, 2)
    assert denied.facts == partial.facts
    assert denied.reviews[0].semantic_window.schema_errors == ["parents.0.1", "parents.1.1"]
    assert denied.diagnostics.termination_counts["retry_ungrounded"] == 1
    assert 'Ошибочные слоты: ["parents.0", "parents.1"]' in prompts[-1]
    assert run({}, 2).facts == denied.facts and len(prompts) == 3


def test_relation_id_recovery_is_exact_and_requires_unique_people():
    from genealogy_extraction.semantic_contract import salvage_relation_ids
    from test_semantic import reply

    valid = reply([1, "First", None, None], [2, "Second", None, None], parents=[[1, "2"]])
    recovered, failures = salvage_relation_ids(valid)
    assert recovered.parents == [[1, 2]] and not failures
    for unknown in (True, 2.0, "02", "Second", " 2", 3, None):
        invalid = dict(valid, parents=[[1, unknown]])
        recovered, failures = salvage_relation_ids(invalid)
        assert not recovered.parents and failures == ["parents.0.1"]
    assert salvage_relation_ids(dict(valid, people=[valid["people"][0]] * 2)) is None


def test_large_partial_response_is_grounded_before_any_new_generation(tmp_path):
    from copy import deepcopy

    answer = deepcopy(GOOD)
    answer["parents"] = [[1, 999]]
    cfg = config(tmp_path / "store", 1)
    req = sample(BIRTH + "\n\n" + ("Дополнительная запись. " * 70 + "\n\n") * 3)
    worker = runtime(cfg, lambda *_: completion(answer), tokenize=lambda _: 100, review=0)
    worker.semantic_store = Memory(cfg)
    result = worker.extract(req)
    assert result.diagnostics.total_generation_calls == 1
    assert len(result.reviews) == 1 and result.reviews[0].status == "partial"
    assert result.diagnostics.semantic_covered_chars == 0 and len(result.facts) == 1


def test_unambiguous_decimal_reference_needs_no_corrective_generation(tmp_path):
    from test_semantic import PEOPLE, SOURCE, reply

    answer = reply(
        (1, PEOPLE[0], "1860-05-06", None),
        (2, PEOPLE[1], None, None),
        marriages=[[1, "2", "1880-04-04"]],
    )
    worker = runtime(config(tmp_path / "store", 1), lambda *_: completion(answer), review=0)
    result = worker.extract(sample(SOURCE))
    assert result.diagnostics.total_generation_calls == 1
    assert result.diagnostics.semantic_covered_chars == len(SOURCE)
    assert any(fact.predicate == "spouse" for fact in result.facts)


def test_overlapping_context_is_not_source_coverage():
    assert covered_chars([(20, 40), (0, 15), (10, 22), (10, 11), (45, 60)]) == 55


@pytest.mark.parametrize("failure", ["invalid", "truncated"])
def test_recovery_children_cannot_cascade_after_restart(tmp_path, failure):
    from genealogy_extraction.semantic_contract import PROMPT

    cfg = config(tmp_path / "store", 1, max_calls=1, checkpoint_ttl=0)
    request = sample("\n\n".join([BIRTH + " Сведения из архива." * 35] * 6))
    calls = []

    def generate(_, body):
        calls.append(body["messages"][0]["content"].removeprefix(PROMPT))
        return completion("bad", reason="length" if failure == "truncated" else "stop")

    for _ in range(10):
        worker = runtime(cfg, generate, tokenize=lambda _: 100)
        worker.semantic_store = Memory(cfg)
        try:
            result = worker.extract(request)
            break
        except ContinueSemantic:
            continue
    else:
        pytest.fail("No terminal checkpoint")
    assert len(result.reviews) > 1
    assert len(calls) == len(result.reviews) + 1
    assert all(
        r.termination_reason == ("generation_limit" if failure == "truncated" else "invalid_output")
        for r in result.reviews
    )
    assert result.diagnostics.semantic_covered_chars == 0
    assert all(r.status == "deferred" for r in result.reviews)
    prior = list(calls)
    assert worker.extract(request).reviews == result.reviews and calls == prior

    # A user-authorized replay uses the same partition even when the per-cycle
    # budget forces several deliveries. Only the rejected children are sent.
    def corrected(_, body):
        calls.append(body["messages"][0]["content"])
        return completion(GOOD)

    for _ in range(10):
        worker = runtime(cfg, corrected, tokenize=lambda _: 100)
        worker.semantic_store = Memory(cfg)
        worker.semantic_store.retry_epoch = 2
        try:
            recovered = worker.extract(request)
            break
        except ContinueSemantic:
            continue
    else:
        pytest.fail("No terminal checkpoint after explicit retry")
    assert len(calls) - len(prior) == len(result.reviews)
    assert recovered.diagnostics.semantic_covered_chars == len(request.text)
    assert [r.context for r in recovered.reviews] == [r.context for r in result.reviews]


def test_resume_after_split_with_one_generation_per_delivery(tmp_path):
    cfg = config(tmp_path / "store", 1, max_calls=1, checkpoint_ttl=0)
    request = sample("\n\n".join([BIRTH] * 4))
    calls = []

    def generate(_, body):
        calls.append(body)
        return completion("truncated", reason="length") if len(calls) == 1 else completion(GOOD)

    for _ in range(6):
        worker = runtime(cfg, generate, tokenize=lambda _: 100)
        worker.semantic_store = Memory(cfg)
        try:
            result = worker.extract(request)
            break
        except ContinueSemantic:
            continue
    else:
        pytest.fail("no progress")
    assert len(calls) == 3
    assert result.diagnostics.semantic_covered_chars == len(request.text)
    assert result.diagnostics.semantic_stages["checkpoint"]["restored"] == 1
    assert len(result.facts) == 1  # Repeated evidence, single canonical fact.
    assert worker.extract(request).model_dump()["facts"] == result.model_dump()["facts"]
    assert len(calls) == 3


def test_breaker_backoff_and_half_open_success(tmp_path, monkeypatch):
    cfg = config(tmp_path / "store", 1, cooldown_seconds=2)
    q = Admission(cfg, Store(cfg), None, lambda: None)
    now = [100]
    monkeypatch.setattr("genealogy_extraction.semantic_queue.time.time", lambda: now[0])
    for seconds in (2, 4, 8):
        host, ticket = q.acquire("extract", set())
        q.release(host, ticket, True)
        assert q.status()[host]["cooling"]
        now[0] += seconds
        assert q.status()[host]["half_open"]
    host, ticket = q.acquire("extract", set())
    q.release(host, ticket)
    assert q.status()[host]["recoveries"] == 1
    assert not q.status()[host]["failures"]


def test_virtual_clock_crosses_900s_and_recovers_without_repeating(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from genealogy_extraction import semantic_pool

    clock = [0]
    monkeypatch.setattr(semantic_pool, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    cfg = config(tmp_path / "work", 1, deadline_seconds=250, window_max_chars=128)
    body = BIRTH + " Р РЋР Р†Р ВµР Т‘Р ВµР Р…Р С‘РЎРЏ Р С‘Р В· Р В°РЎР‚РЎвЂ¦Р С‘Р Р†Р В°."
    req = sample("\n\n".join([body] * 4))

    def generate(_, body):
        clock[0] += 230
        return completion(GOOD)

    for cycle in range(4):
        provider = runtime(cfg, generate, tokenize=lambda _: 100)
        provider.semantic_store = Memory(cfg)
        if cycle < 3:
            with pytest.raises(ContinueSemantic):
                provider.extract(req)
        else:
            result = provider.extract(req)
    assert clock[0] == 920
    assert result.diagnostics.semantic_covered_chars == len(req.text)
    assert result.diagnostics.semantic_stages["checkpoint"]["restored"] == 3


def test_large_whitespace_tail_is_verified_without_extra_inference(tmp_path):
    cfg = config(tmp_path / "work", 1, window_max_chars=8192)
    calls = []

    def generate(_, body):
        calls.append(body)
        return completion(GOOD)

    provider = runtime(cfg, generate, tokenize=lambda _: 100)
    provider.semantic_store = Memory(cfg)
    req = sample(BIRTH + " " * 37003)
    result = provider.extract(req)
    assert result.diagnostics.semantic_covered_chars == len(req.text)
    assert len(calls) == 1


def test_tokenization_cache_is_page_local_and_exact(tmp_path):
    cfg = config(tmp_path / "work", 1, window_max_chars=128, metadata_ttl_seconds=30)
    calls = []

    def count(source):
        calls.append(source)
        return 100

    body = BIRTH + " РЎРІРµРґРµРЅРёСЏ РёР· Р°СЂС…РёРІР°."
    provider = runtime(cfg, lambda *_: completion(GOOD), tokenize=count)
    req = sample("\n\n".join([body] * 3))
    result = provider.extract(req)
    assert result.diagnostics.total_generation_calls == 3
    assert len(calls) == 2  # Last paragraph has no trailing separator.
    assert result.diagnostics.semantic_stages["endpoint_0"]["tokenization_hits"] == 1
    provider.extract(req)
    assert len(calls) == 4


def test_all_endpoints_recover_after_outage(tmp_path):
    import httpx

    cfg = config(tmp_path / "store", 2, retries=1, cooldown_seconds=0.01)
    failed = set()

    def offline(host, body):
        failed.add(host)
        raise httpx.ConnectError("offline")

    worker = runtime(cfg, offline)
    worker.semantic_store = Memory(cfg)
    with pytest.raises(ContinueSemantic):
        worker.extract(sample(BIRTH))
    assert len(failed) == 2
    worker = runtime(cfg, lambda *_: completion(GOOD))
    worker.semantic_store = Memory(cfg)
    result = worker.extract(sample(BIRTH))
    assert len(result.facts) == 1
    assert sum(m.get("recoveries", 0) for m in result.diagnostics.semantic_stages.values()) == 1


def test_ledger_dispatches_ready_work_during_grounding(tmp_path, monkeypatch):
    from threading import Event

    from genealogy_extraction import semantic_scheduler

    second = Event()
    calls = []

    def generate(_, body):
        calls.append(body)
        if len(calls) == 2:
            second.set()
        return completion(GOOD)

    original = semantic_scheduler.window_grounding

    def verify(*args):
        assert second.wait(3)
        return original(*args)

    monkeypatch.setattr(semantic_scheduler, "window_grounding", verify)
    cfg = config(tmp_path / "db", 1, window_max_chars=128)
    worker = runtime(cfg, generate, tokenize=lambda _: 100)
    worker.semantic_store = Memory(cfg)
    body = BIRTH + " Сведения из архива."
    worker.extract(sample(body + "\n\n" + body))
    assert len(calls) == 2


def test_unit_timeout_counts_wait_and_does_not_release_live_owner(tmp_path):
    cfg = config(tmp_path / "db", 1, unit_seconds=0.05, deadline_seconds=10)
    store = Memory(cfg)
    admission = Admission(cfg, store, None, lambda: None)
    host, ticket = admission.acquire("extract", set(), "first")
    worker = runtime(cfg, lambda *_: pytest.fail("busy slot"))
    worker.semantic_store = store
    try:
        with pytest.raises(ContinueSemantic):
            worker.extract(sample(BIRTH))
        metrics = store.update(store.key, lambda state: state["progress"]["metrics"])
        assert metrics["generation_calls"] == 0 and 0.04 <= metrics["wait_seconds"] < 3
        assert admission.status()[host]["busy"]
    finally:
        admission.release(host, ticket)


def test_durable_timeout_drains_response_without_publishing_late_result(tmp_path):
    import time

    cfg = config(tmp_path / "db", 1, deadline_seconds=0.25)
    store = Memory(cfg)

    def slow(*_):
        time.sleep(0.35)
        return completion(GOOD)

    worker = runtime(cfg, slow)
    worker.semantic_store = store
    with pytest.raises(ContinueSemantic):
        worker.extract(sample(BIRTH))
    data = store.update(store.key, lambda state: state)
    assert not data["rows"]
    assert data["progress"]["metrics"]["generation_calls"] == 1
    slot = store.update("pool", lambda state: next(iter(state["slots"].values())))
    assert not slot["owner"] and not slot["dirty"] and not slot["probing"]
    assert "operation" not in slot and slot["until"] == 0
