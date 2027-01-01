"""Offline end-to-end 4.2 checks, including ledger resume and adversarial HTTP replies."""

import json
from collections import Counter
from threading import Barrier

import httpx
import pytest
from genealogy_extraction.qwen import QwenClient, QwenContextExceeded, QwenSettings
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_resume import ContinueSemantic
from genealogy_extraction.semantic_v42 import Votes, partial_votes
from test_semantic import completion, sample
from test_semantic_resume import Memory
from test_semantic_scheduler import BIRTH, config, runtime
from test_semantic_v41 import WEDDING, run

DAD = "Василий Львович Мартынов"
MOM = "Елена Даниловна Фомина"
KID = "Алла Васильевна Мартынова"
OTHER = "Олег Васильевич Мартынов"
FAMILY = f"{DAD} и {MOM} поженились. Их дети: {KID} и {OTHER}."


def exercise(tmp_path, text, answer, *, n=1, review=10, store=None, durable=True, **options):
    pool = config(tmp_path / "db", n, **options)
    worker = runtime(pool, answer, review=review, tokenize=lambda _: 100)
    worker.client.settings = worker.client.settings.model_copy(update={"semantic_version": "4.2"})
    if durable:
        worker.semantic_store = store or Memory(pool)
    return worker.extract(sample(text))


def packet(body):
    return json.loads(body["messages"][-1]["content"].removesuffix("\n/no_think"))


def accept(host, body):
    return completion(dict(confirmed=list(packet(body)["candidates"])))


def stats(result):
    return result.diagnostics.semantic_stages["semantic_42"]


def test_reviewer_length_splits_only_missing_ids_and_keeps_good_siblings(tmp_path):
    packets = []

    def answer(host, body):
        keys = list(packet(body)["candidates"])
        packets.append(keys)
        assert body["max_tokens"] > 512
        schema = body["response_format"]["schema"]
        assert "$ref" not in json.dumps(schema)
        if len(packets) == 1:
            assert "additional_facts" in schema["properties"]
            return completion({"confirmed": ["F1", {}, 42], "uncertain": keys[1:]})
        assert "additional_facts" not in schema["properties"]
        if len(packets) == 2:
            return completion('{"confirmed":["F2"],"rejected":["F', "length")
        return accept(host, body)

    result = exercise(tmp_path, FAMILY, answer)
    assert packets == [
        ["F1", "F2", "F3", "F4", "F5"],
        ["F2", "F3", "F4", "F5"],
        ["F3", "F4"],
        ["F5"],
    ]
    assert len(result.facts) == 5
    assert stats(result)["partial_votes"] == stats(result)["generation_limit"] == 1
    assert stats(result)["review_success"] == 2
    assert stats(result)["reference"] == 2
    replay = exercise(tmp_path, FAMILY, lambda *_: pytest.fail("repeated generation"))
    assert replay.facts == result.facts


@pytest.mark.parametrize(
    "bad",
    [
        '{"confirmed":["F1"],"confirmed":[]}',
        '{"x":["F1"]}',
        '{"confirmed":["F1"]} extra',
        '{"confirmed":["F1"],"rejected":[NaN]',
        '{"confirmed":["F1"',
    ],
)
def test_invalid_prefix_does_not_vote(bad):
    assert partial_votes(bad).confirmed is None


def test_limit_retry_cap_and_resume_after_split(tmp_path):
    calls = []

    def answer(host, body):
        calls.append(list(packet(body)["candidates"]))
        if len(calls) == 1:
            return completion({"uncertain": ["F1", "F2"]})
        if len(calls) == 2:
            return completion('{"confirmed":[', "length")
        return accept(host, body)

    with pytest.raises(ContinueSemantic):
        exercise(tmp_path, WEDDING, answer, max_calls=3)
    result = exercise(tmp_path, WEDDING, answer, max_calls=3)
    assert len(result.facts) == 2 and len(calls) == 4
    assert calls[-2:] == [["F1"], ["F2"]]
    assert stats(result)["restored"] == 3


def test_unending_truncation_cannot_loop(tmp_path):
    calls = []

    def answer(host, body):
        calls.append(body["max_tokens"])
        return completion("{", "length")

    result = exercise(tmp_path, BIRTH, answer)
    assert len(calls) == 6 and calls[-1] > calls[-3] > 512
    assert stats(result)["technical_recovered"] == len(result.facts) == 1


@pytest.mark.parametrize(
    "review,expected",
    [(dict(confirmed=["F1"]), 1), (dict(rejected=["F1"]), 0), (dict(uncertain=["F1"]), 0), ({}, 0)],
)
def test_real_denial_requires_targeted_verification(tmp_path, review, expected):
    calls = []
    result = run(tmp_path, BIRTH, [dict(rejected=["F1"]), review], version="4.2", calls=calls)
    assert len(calls) == 2 and len(result.facts) == expected
    assert not stats(result).get("technical_recovered")


def test_missing_votes_must_remain_visible_after_evidence_recovery(tmp_path):
    result = run(tmp_path, BIRTH, [{}, {}], version="4.2")
    assert len(result.facts) == stats(result)["technical_recovered"] == 1
    assert stats(result)["missing_votes"] == 2
    assert any(issue[0] == "uncertain" for issue in result.reviews[0].semantic_window.v4_review)


def test_pinning_is_job_local_and_cannot_be_set_from_environment(monkeypatch):
    from genealogy_extraction.semantic_v41 import enabled

    monkeypatch.setenv("GP_SEMANTIC_41", "1")
    settings = QwenSettings(semantic_version="4.0")
    assert enabled(settings)
    assert not enabled(settings.for_semantic_job("4.0", pinned=True))
    assert enabled(settings.for_semantic_job("4.1", pinned=True))
    assert enabled(settings) and "semantic_pinned" not in QwenSettings.model_fields


def test_additional_object_needs_quote_direction_and_second_reader(tmp_path):
    text = f"{DAD} был назван отцом Аллы Васильевны Мартыновой."
    row = dict(k="parent", a="P01", b="P02", v=None, q=text)
    proposals = [{}, row, dict(row, a="P02", b="P01"), dict(row, q="не цитата")]
    result = run(
        tmp_path, text, [dict(additional_facts=proposals), dict(confirmed=["A1"])], version="4.2"
    )
    assert len(result.facts) == 1 and result.facts[0].source_refs[0].quote == text
    assert stats(result)["new_evidence"] == 1 and stats(result)["unsupported"] >= 1
    assert stats(result)["shape"] == stats(result)["invalid_quote"] == 1
    state = result.reviews[0].semantic_window
    assert state.v4_revision == 7
    assert set(rebuild(result.request, [state])[1]) == {result.facts[0].id}
    state.v4_evidence[0] = ("parent", "P02", "P01", None, 0, len(text))
    with pytest.raises(ValueError):
        rebuild(result.request, [state])


@pytest.mark.parametrize(
    "text",
    [
        f"{DAD} и {MOM} были свидетелями на свадьбе.",
        f"{DAD} — крёстный отец Аллы Васильевны Мартыновой.",
        f"{DAD} и {MOM} подали заявление на развод.",
        f"{DAD} не является отцом Аллы Васильевны Мартыновой.",
        f"Возможно, {DAD} и {MOM} поженились.",
        f"{DAD} и {MOM} присутствовали на свадьбе друзей.",
        f"{DAD} и {MOM} были соседями.",
        f"{DAD} и {MOM} собирались заключить брак.",
    ],
)
def test_bad_relations_cannot_be_voted_in(tmp_path, text):
    def answer(host, body):
        rows = [
            [k, "P01", "P02", None, text]
            for k in ("parent", "spouse", "divorce", "adoptive_parent")
        ]
        return completion(dict(confirmed=list(packet(body)["candidates"]), additional_facts=rows))

    assert not exercise(tmp_path, text, answer).facts


@pytest.mark.parametrize(
    "text,expected",
    [
        (FAMILY, {"parent": 4, "spouse": 1}),
        (f"{DAD} — биологический отец Аллы Васильевны Мартыновой.", {"biological_parent": 1}),
        (f"{DAD} удочерил Аллу Васильевну Мартынову.", {"adoptive_parent": 1}),
        (f"{DAD} и {MOM} — родители детей: {KID} и {OTHER}.", {"parent": 4}),
        (f"{DAD} и {MOM} развелись 1 июня 1920 года.", {"divorce": 1, "divorce_date": 1}),
    ],
)
def test_technical_failure_keeps_independently_verified_claims(tmp_path, text, expected):
    result = exercise(tmp_path, text, lambda *_: httpx.Response(503), retries=0, durable=False)
    assert Counter(f.predicate for f in result.facts) == expected
    assert stats(result)["technical_recovered"] == len(result.facts)
    assert stats(result)["unavailable"] == 1


def test_unconfirmed_delivery_is_not_resubmitted(tmp_path):
    sent = []

    def timeout(host, body):
        sent.append(host)
        raise httpx.ReadTimeout("generation")

    with pytest.raises(ContinueSemantic):
        exercise(tmp_path, BIRTH, timeout, n=2, retries=3)
    assert len(sent) == 1


def test_two_hosts_work_concurrently(tmp_path):
    hosts = set()
    barrier = Barrier(2, timeout=8)

    def answer(host, body):
        hosts.add(host)
        barrier.wait()
        return accept(host, body)

    result = exercise(tmp_path, BIRTH + "\n\n" + FAMILY, answer, n=2)
    assert len(hosts) == 2 and len(result.facts) == 6
    stages = result.diagnostics.semantic_stages
    assert stages["scheduler"]["peak_parallelism"] == 2
    for i in range(2):
        assert stages[f"endpoint_{i}"]["prompt_tokens"] == 70
        assert stages[f"endpoint_{i}"]["tokenization_seconds"] >= 0


def test_node_failover_on_safe_failure(tmp_path):
    hosts = []

    def answer(host, body):
        hosts.append(host)
        return httpx.Response(503) if len(hosts) == 1 else accept(host, body)

    assert len(exercise(tmp_path, BIRTH, answer, n=2, retries=1).facts) == 1
    assert len(set(hosts)) == 2


def test_context_cache_checks_output_on_every_hit_and_bounds_preflight():
    calls = Counter()

    def handle(req):
        calls[req.url.path] += 1
        if req.url.path == "/v1/chat/completions":
            return completion({"confirmed": ["F1"]})
        assert req.extensions["timeout"]["read"] <= 6
        if req.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 1024}})
        if req.url.path == "/apply-template":
            return httpx.Response(200, json=dict(prompt="template"))
        return httpx.Response(200, json=dict(tokens=[1] * 970))

    cfg = QwenSettings(
        url="http://test.invalid", discover_context=True, max_tokens=900, timeout_seconds=300
    )
    client = QwenClient(cfg, transport=httpx.MockTransport(handle))
    client.compact = client.drain_generation = True
    client.metadata_cache = {}, 30
    client.prompt_cache = {}, 30, b"profile"
    for text in ("one", "two", "one"):
        with pytest.raises(QwenContextExceeded):
            client.complete("semantic", text, Votes, max_output_tokens=700)
    assert calls == {"/props": 1, "/apply-template": 2, "/tokenize": 2}


@pytest.mark.parametrize("version,revision", [("4.1", 6), ("4.2", 7)])
def test_resume_on_original_revision_after_switch(tmp_path, version, revision):
    class Keys(Memory):
        def open(self, key, compatible_keys=()):
            if hasattr(self, "key"):
                assert self.key in compatible_keys
            return super().open(getattr(self, "key", key))

    db = Keys(config(tmp_path / "db", 1))
    first = run(tmp_path, BIRTH, [dict(confirmed=["F1"])], version=version, store=db)
    again = run(tmp_path, BIRTH, [], version="4.0", store=db)
    assert first.facts == again.facts and again.reviews[0].semantic_window.v4_revision == revision


def test_precise_date_refines_registration_year(tmp_path):
    text = f"{MOM} в 1910 году зарегистрировала брак с Василием Львовичем Мартыновым. Полная дата регистрации — 4 июня 1910 года."
    result = exercise(tmp_path, text, accept)
    assert [f.value.value for f in result.facts if f.predicate == "marriage_date"] == ["1910-06-04"]


def test_disputed_lifetime_cannot_be_restored_by_transport_failure(tmp_path):
    text = "Фёдор Никитич Сомов родился 1 июля 1900 года и умер 2 сентября 1899 года."
    result = exercise(tmp_path, text, lambda *_: httpx.Response(503), retries=0, durable=False)
    assert not result.facts and not stats(result).get("technical_recovered")


def test_no_automatic_acceptance_for_ambiguous_or_additional_claims(tmp_path):
    text = f"{DAD} был назван отцом Аллы Васильевны Мартыновой."
    row = dict(k="parent", a="P01", b="P02", v=None, q=text)
    result = run(tmp_path, text, [dict(additional_facts=[row])], version="4.2", review=0)
    assert not result.facts and stats(result)["uncertain"] == 1


def test_compatible_llama_estimate_uses_rendered_prompt_and_exact_count_near_limit():
    calls = []

    def handle(req):
        calls.append(req.url.path)
        if req.url.path == "/apply-template":
            return httpx.Response(200, json=dict(prompt="ж" * (10 if len(calls) == 1 else 600)))
        if req.url.path == "/tokenize":
            return httpx.Response(200, json=dict(tokens=[1] * 2030))
        return completion({})

    cfg = QwenSettings(
        url="http://test.invalid", tokenizer="estimate", max_tokens=512, context_tokens=2048
    )
    client = QwenClient(cfg, transport=httpx.MockTransport(handle))
    client.compact = client.drain_generation = True
    client.complete("semantic", "one", Votes)
    with pytest.raises(QwenContextExceeded):
        client.complete("semantic", "two", Votes)
    assert calls == ["/apply-template", "/v1/chat/completions", "/apply-template", "/tokenize"]


@pytest.mark.parametrize("failure", ["dump", "up", "health", None])
def test_deployment_rolls_back_without_restoring_over_live_data(monkeypatch, failure):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import deploy_semantic_v42 as deploy

    calls = []

    def record(name):
        calls.append(name)
        if name == failure:
            raise RuntimeError("controlled failure")

    monkeypatch.setattr(deploy.signal, "SIGHUP", 1, raising=False)
    monkeypatch.setattr(deploy.signal, "signal", lambda *_: None)
    monkeypatch.setattr(deploy, "docker", lambda *a, **kw: record("stop"))
    monkeypatch.setattr(deploy, "up", lambda cmd: record("up" if cmd == ["new"] else "rollback"))
    monkeypatch.setattr(
        deploy, "ready", lambda roles, ids: record("health" if ids == "new" else "restored")
    )

    def switch():
        deploy.switch(
            ["old"], ["new"], "old", "new", lambda: record("idle"), lambda: record("dump")
        )

    if failure:
        with pytest.raises(RuntimeError, match="controlled failure"):
            switch()
        assert calls[-2:] == ["rollback", "restored"]
    else:
        switch()
        assert calls == ["stop", "idle", "stop", "idle", "dump", "up", "health"]


def test_collective_parent_binding_only_to_named_children(tmp_path):
    text = f"{KID} родилась 2 мая 1911 года, {OTHER} родился 6 марта 1915 года. Родители обоих детей — {DAD} и {MOM}."
    result = exercise(tmp_path, text, lambda *_: httpx.Response(503), retries=0, durable=False)
    assert sum(f.predicate == "parent" for f in result.facts) == 4
    assert not any(f.predicate == "spouse" for f in result.facts)


def test_remarriage_uses_only_the_named_previous_spouse(tmp_path):
    text = f"Брак {DAD} и {MOM} расторгнут 1 мая 1901 года. После развода Василий повторно вступил в брак с Юлией Ивановной Лапиной 6 июня 1904 года. Их дочь {KID}."
    result = exercise(tmp_path, text, accept)
    assert Counter(f.predicate for f in result.facts) == {
        "divorce": 1,
        "divorce_date": 1,
        "marriage_date": 1,
        "spouse": 1,
        "parent": 2,
    }
    former = next(m.id for m in result.mentions if m.name.value == MOM)
    assert all(
        former != f.subject_id and former not in f.depends_on_ids
        for f in result.facts
        if f.predicate in {"parent", "spouse", "marriage_date"}
    )


def test_incompatible_roles_never_accepted_on_failure(tmp_path):
    text = f"{DAD} — отец Аллы Васильевны Мартыновой. Тот же {DAD} и та же Алла Васильевна Мартынова поженились."
    result = exercise(tmp_path, text, accept)
    assert not any(f.predicate in {"parent", "spouse"} for f in result.facts)


def test_explicit_repetition_does_not_break_namesake_tie():
    from genealogy_extraction.semantic_v4 import analyze, identity_plan

    text = f"{KID} родилась 2 мая 1901 года. Другая {KID} родилась 3 мая 1911 года. Та же {KID} умерла 5 июня 1943 года."
    records = analyze(text, 7)
    assert len(set(identity_plan(text, records).values())) == 3


def test_acceptance_rejects_simulation_slow_run_or_failed_reviewer(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v41 import DATES, RELATIONS, VALUES, metrics
    from verify_semantic_v42 import assess

    row = dict(
        seconds=120,
        chars=4950,
        performance_target_seconds=120,
        calls=2,
        complete=True,
        replay_ok=True,
        homonym_merges=0,
        quotes_invalid=0,
        node_generation_ms={"endpoint_0_ms": 100, "endpoint_1_ms": 100},
        scores={k: metrics(1, 0, 0) for k in DATES | RELATIONS | VALUES},
        all=metrics(12, 0, 0),
        review_diagnostics={"candidates": 12, "checked": 12, "review_requested": 1},
    )
    assert assess([row], True, True)["thresholds_met"] is False
    row["review_diagnostics"]["review_success"] = 1
    assert assess([row], False, True)["thresholds_met"] is None
    assert assess([row], True, True)["thresholds_met"] is True
    assert assess([dict(row, seconds=121)], True, True)["thresholds_met"] is False


def test_lost_review_waits_for_idle_and_restores_primary(tmp_path):
    text = "Антон Миронович Белов родился 6 марта 1884 года."
    pool = config(tmp_path / "loss", 2, retries=0, cooldown_seconds=0.01)
    calls = []
    probes = iter([True, False])

    def generate(host, body):
        calls.append((host, packet(body)["candidates"]))
        if len(calls) == 1:
            return completion({"uncertain": ["F1"]})
        if len(calls) == 2:
            raise httpx.ReadTimeout("lost review")
        return accept(host, body)

    def delivery():
        worker = runtime(pool, generate, slots=lambda: next(probes), tokenize=lambda _: 100)
        worker.client.settings = worker.client.settings.model_copy(
            update={"semantic_version": "4.2"}
        )
        worker.semantic_store = Memory(pool)
        return worker.extract(sample(text))

    for _ in range(2):
        with pytest.raises(ContinueSemantic):
            delivery()
        assert len(calls) == 2
    result = delivery()
    assert len(calls) == 3 and stats(result)["restored"] == 1
    assert len(result.facts) == 1 and result.reviews[0].status == "completed"


def test_review_budget_resumes_without_confirmed_siblings(tmp_path):
    source = "Валерий Львович Орлов и Тамара Юрьевна Сомова поженились 9 мая 1912 года."
    calls = []

    def answer(host, body):
        calls.append(list(packet(body)["candidates"]))
        if len(calls) == 1:
            return completion({"uncertain": ["F1", "F2"]})
        if len(calls) == 2:
            return completion('{"confirmed":["F1"],"uncertain":[', "length")
        return accept(host, body)

    with pytest.raises(ContinueSemantic):
        exercise(tmp_path, source, answer, review=1)
    result = exercise(tmp_path, source, answer, review=1)
    assert len(result.facts) == 2
    assert calls == [["F1", "F2"], ["F1", "F2"], ["F2"]]


def test_long_document_resumes_with_exactly_one_vote_per_record(tmp_path):
    source = "\n\n".join(
        f"Павел Игоревич {name} родился 14 апреля {year} года. " + "Сведения из анкеты. " * 50
        for year, name in enumerate(
            "Ветров Орлов Лебедев Власов Белов Воронов Минин Захаров Петров Комаров "
            "Громов Карпов Самойлов Чижов Рыбаков Зимин Данилов Павлов Серов Крылов".split(),
            1840,
        )
    )
    sent = Counter()
    hosts = set()

    def answer(host, body):
        sent[packet(body)["text"]] += 1
        hosts.add(host)
        return accept(host, body)

    for _ in range(15):
        try:
            result = exercise(tmp_path, source, answer, n=2, max_calls=4)
            break
        except ContinueSemantic:
            continue
    else:
        pytest.fail("No completion")
    assert len(hosts) == 2 and len(sent) == len(result.facts) == 20
    assert set(sent.values()) == {1}
    assert result.diagnostics.semantic_covered_chars == len(source)
    assert all(r.status == "completed" for r in result.reviews)
    assert all(f.source_refs[0].quote in source for f in result.facts)


def test_old_failed_review_checkpoint_is_replaced_once(tmp_path, monkeypatch):
    from genealogy_extraction import compatibility

    class PreviousStore(Memory):
        def open(self, key, compatible_keys=()):
            if hasattr(self, "key"):
                assert self.key in compatible_keys
                key = self.key
            return super().open(key)

    db = PreviousStore(config(tmp_path / "db", 1))
    source = "Юрий Матвеевич Игнатов родился 20 мая 1882 года."
    with monkeypatch.context() as patch:
        patch.setattr(
            compatibility,
            "runtime_implementation_digest",
            lambda: "e08083c571db6b876b0581433f0c5d203f3a08e6c16bf91080323e83f22bf04d",
        )
        with pytest.raises(ContinueSemantic):
            run(tmp_path, source, [{"uncertain": ["F1"]}], version="4.2", store=db, max_calls=1)

    calls = []
    # Materialize the empty review and model the original transport-failure
    # marker left in its row before the enclosing window could be committed.
    run(tmp_path, source, [{}], version="4.2", store=db, max_calls=1)

    def interrupted(state):
        rows = state["rows"]
        for key in list(rows):
            if key.endswith("/r0"):
                rows[key]["metrics"]["generation_uncertain"] = 1
            elif "specialty" not in rows[key]:
                del rows[key]

    db.update(db.key, interrupted)
    result = run(
        tmp_path, source, [{"confirmed": ["F1"]}], version="4.2", store=db, calls=calls, max_calls=1
    )
    assert len(result.facts) == len(calls) == 1
    db.update(db.key, interrupted)
    assert run(tmp_path, source, [], version="4.2", store=db, max_calls=1).facts == result.facts


@pytest.mark.parametrize(
    "index,revision",
    [
        (21, 6),
        (22, 7),
        (24, 6),
        (25, 7),
        (27, 6),
        (28, 7),
        (30, 6),
        (31, 7),
        (33, 6),
        (34, 7),
        (36, 6),
        (37, 7),
    ],
)
def test_previous_batch_layout(tmp_path, index, revision):
    class Prior(Memory):
        def open(self, key, compatible_keys=()):
            return super().open(compatible_keys[index])

    store = Prior(config(tmp_path / "db", 1))
    first = exercise(tmp_path, BIRTH, accept, store=store)
    assert first.reviews[0].semantic_window.v4_revision == revision
    replay = exercise(tmp_path, BIRTH, lambda *_: pytest.fail("duplicate"), store=store)
    assert replay.facts == first.facts


def test_legacy_failed_primary_does_not_freeze_unrelated_review(tmp_path, monkeypatch):
    from genealogy_extraction import semantic_v42

    monkeypatch.setattr(semantic_v42, "BATCH_SIZE", 1)
    db = Memory(config(tmp_path / "db", 1))
    source = "Нина Викторовна Озерова и Олег Петрович Корнев поженились 4 мая 1908 года."
    run(
        tmp_path,
        source,
        [{"confirmed": ["F1"]}, {"uncertain": ["F2"]}, {"confirmed": ["F2"]}],
        version="4.2",
        store=db,
        max_calls=3,
    )

    def legacy(state):
        rows = state["rows"]
        for key in list(rows):
            if key.endswith("/p0"):
                rows[key].update(votes={}, metrics={"generation_uncertain": 1})
            elif "specialty" not in rows[key]:
                del rows[key]

    db.update(db.key, legacy)
    sent = []

    def recover(host, body):
        sent.append(list(packet(body)["candidates"]))
        return completion({"uncertain" if len(sent) == 1 else "confirmed": ["F1"]})

    result = exercise(tmp_path, source, recover, store=db, review=8, max_calls=3)
    assert sent == [["F1"], ["F1"]]
    assert len(result.facts) == 2
    db.update(db.key, legacy)
    assert (
        exercise(tmp_path, source, recover, store=db, review=8, max_calls=3).facts == result.facts
    )
    assert len(sent) == 2
