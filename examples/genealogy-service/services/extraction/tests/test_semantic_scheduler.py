"""Offline scheduler contracts. No real model or broker required."""

import json
import multiprocessing
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock

import httpx
import pytest
from genealogy_extraction.compatibility import semantic_result
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_benchmark import (
    Rows,
    accepted,
    evidence,
    replay_transport,
    score,
    score_graph,
)
from genealogy_extraction.semantic_contract import PROMPT
from genealogy_extraction.semantic_queue import Admission, Store
from genealogy_matching.relationships import context_from_extraction, extract_direct_evidence
from test_semantic import completion, reply, sample

NAMES = [
    "Фёдор Никитич Сомов",
    "Пётр Фёдорович Сомов",
    "Семён Петрович Сомов",
    "Лев Семёнович Сомов",
    "Иван Львович Сомов",
]
BIRTH = f"{NAMES[0]} родился 1 июля 1900 года."
GOOD = reply((1, NAMES[0], "1900-07-01", None))
BAD = reply((1, NAMES[0], "1900-07-09", None))


def config(db, n=2, **options):
    return SemanticPool(
        database=db,
        endpoints=[
            dict(
                url=f"http://host-{i}.invalid",
                model=f"test-{i}",
                context_tokens=4096,
                max_tokens=2048,
                disable_qwen_thinking=True,
            )
            for i in range(n)
        ],
        **options,
    )


def runtime(cfg, generate, *, review=2, slots=None, tokenize=None):
    def handle(req):
        if req.url.path == "/slots":
            return httpx.Response(200, json=[{"is_processing": slots()}])
        body = json.loads(req.content)
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": body["messages"][0]["content"]})
        if req.url.path == "/tokenize":
            count = (
                tokenize(body["content"])
                if tokenize
                else (5000 if "\n\n" in body["content"].removeprefix(PROMPT).strip() else 70)
            )
            return httpx.Response(200, json={"tokens": [0] * count})
        assert req.url.path == "/v1/chat/completions"
        assert body["chat_template_kwargs"]["enable_thinking"] is False
        return generate(req.url.host, body)

    settings = QwenSettings(semantic_pool=cfg, review_max_calls=review)
    return SemanticExtractor(QwenClient(settings, transport=httpx.MockTransport(handle)))


@pytest.mark.parametrize("n", [1, 2, 4])
@pytest.mark.parametrize("case_id", ["chronicle", "control"])
def test_historical_replay(tmp_path, n, case_id):
    case = json.loads(
        (Path(__file__).parent / "fixtures/semantic-research.json").read_text(encoding="utf-8")
    )[case_id]
    client = QwenClient(
        QwenSettings(semantic_pool=config(tmp_path / "db", n)), transport=replay_transport(case)
    )
    result = SemanticExtractor(client).extract(sample(case["gold"]["text"]))
    rows = Rows()
    rows.projected(result)
    graph = score_graph(result, case["gold"])
    assert accepted(
        dict(
            status="complete",
            final=score(rows, case["gold"]),
            genealogy=graph,
            evidence=evidence(result),
        )
    )
    assert (len(result.mentions), graph["proposed"]) == (
        (17, 23) if case_id == "chronicle" else (6, 4)
    )
    assert result.diagnostics.total_generation_calls == 1 and not result.diagnostics.review_calls


def test_parallel_anchors_and_output_order(tmp_path):
    records = [
        f"{a} родился 1 июля {1800 + 30 * i} года. {b} родился 1 июля {1830 + 30 * i} года. {a} — отец {b}."
        for i, (a, b) in enumerate(zip(NAMES[:-1], NAMES[1:], strict=True))
    ]
    request = sample("\n\n".join(records))
    expected = None
    for n in (1, 2, 4):
        order = []

        def generate(host, body, order=order):
            i = records.index(body["messages"][0]["content"].removeprefix(PROMPT).strip())
            time.sleep(0.06 * (4 - i))
            order.append(i)
            return completion(
                reply(
                    (1, NAMES[i], f"{1800 + 30 * i}-07-01", None),
                    (2, NAMES[i + 1], f"{1830 + 30 * i}-07-01", None),
                    parents=[(2, 1)],
                )
            )

        result = runtime(config(tmp_path / "db", n), generate).extract(request)
        assert len(result.mentions) == 5 and len(result.facts) == 9
        assert result.diagnostics.duplicates == 3
        assert result.diagnostics.semantic_stages["scheduler"]["peak_parallelism"] == n
        assert result.diagnostics.termination_counts["context_limit"] == 3
        if n > 1:
            assert order != sorted(order)
        value = semantic_result(result.model_dump(mode="json"))
        if expected is not None:
            assert expected == value
        expected = value
        edges = extract_direct_evidence(context_from_extraction(result)).proposals
        assert len(edges) == 4 and all(e.status == "proposed" for e in edges)


def test_documents_share_slots(tmp_path):
    lock = Lock()
    active = set()
    peak = []

    def generate(host, body):
        with lock:
            assert host not in active
            active.add(host)
            peak.append(len(active))
        time.sleep(0.065)
        with lock:
            active.remove(host)
        return completion(GOOD)

    def run(i):
        return runtime(config(tmp_path / "db"), generate).extract(
            sample(BIRTH).model_copy(update={"document_id": f"d{i}"})
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run, range(6)))
    assert max(peak) == 2 and len(peak) == 6
    assert len({r.mentions[0].id for r in results}) == 6


def test_dynamic_roles_retry_and_source_check(tmp_path):
    calls = []

    def generate(host, body):
        calls.append(host)
        if len(calls) == 1:
            return httpx.Response(503)
        if len(calls) == 2:
            return completion(BAD)
        return completion(dict(text="9 июля 1900 года", start=BIRTH.index("1 июля")))

    result = runtime(config(tmp_path / "db"), generate).extract(sample(BIRTH))
    assert calls[0] != calls[1] == calls[2]
    assert not result.facts and result.diagnostics.review_calls == 1
    assert result.diagnostics.total_generation_calls == 3
    assert result.diagnostics.total_prompt_tokens == 140
    assert result.diagnostics.total_completion_tokens == 60
    assert sum(d.get("switches", 0) for d in result.diagnostics.semantic_stages.values()) == 1
    assert NAMES[0] not in json.dumps(result.diagnostics.semantic_stages, ensure_ascii=False)


def test_timeout_needs_idle_confirmation(tmp_path):
    cfg = config(tmp_path / "db", 1, retries=0, cooldown_seconds=0.01)
    calls = []

    def generate(host, body):
        calls.append(host)
        if len(calls) == 1:
            raise httpx.ReadTimeout("still running")
        return completion(GOOD)

    for busy in (True, True, False):
        result = runtime(cfg, generate, slots=lambda busy=busy: busy).extract(sample(BIRTH))
        assert bool(result.facts) == (not busy)
        assert len(calls) == (1 if busy else 2)


def test_cancel_restart_and_discard_late_results(tmp_path):
    cfg = config(tmp_path / "db")
    cancelled = Event()
    release = Event()
    calls = []
    request = sample(BIRTH + "\n\n" + BIRTH + " Это другой человек.")

    def generate(host, body):
        other = "другой" in body["messages"][0]["content"]
        calls.append(other)
        if other:
            release.wait(2)
        return completion(GOOD)

    provider = runtime(cfg, generate)

    def cancel():
        if cancelled.is_set():
            raise TimeoutError

    provider.check_cancelled = cancel
    saved = []

    def checkpoint(result):
        saved.append(result.model_dump_json())
        cancelled.set()

    provider.checkpoint_observer = checkpoint
    try:
        with pytest.raises(TimeoutError):
            provider.extract(request)
    finally:
        release.set()
    assert len(saved) == 1
    result = runtime(cfg, generate, slots=lambda: False).extract(request)
    assert calls.count(False) == 1 and len(result.mentions) == len(result.facts) == 2
    assert result.diagnostics.duplicates == 0
    restored = runtime(cfg, generate, slots=lambda: False)
    restored.resume_from = ExtractionResult.model_validate_json(saved[0])
    assert restored.extract(request).facts == result.facts and calls.count(False) == 1


def test_checkpoint_review_only_and_verified_repair(tmp_path):
    cfg = config(tmp_path / "db", 1, retries=0, cooldown_seconds=0.01)
    calls = []

    def generate(host, body):
        calls.append(len(body["messages"]))
        if calls == [1]:
            return completion(BAD)
        if len(calls) == 2:
            return httpx.Response(503)
        return completion(dict(text="1 июля 1900 года", start=BIRTH.index("1 июля")))

    first = runtime(cfg, generate).extract(sample(BIRTH))
    assert first.reviews[0].semantic_window.phase == "review_pending"
    restored = runtime(cfg, generate)
    restored.resume_from = first
    result = restored.extract(sample(BIRTH))
    assert calls == [1, 2, 2] and result.facts[0].value.value == "1900-07-01"


@pytest.mark.parametrize("limits,expected", [({"max_calls": 1}, 1), ({"max_tokens": 5}, 0)])
def test_reservations_bound_parallel_calls(tmp_path, limits, expected):
    calls = []

    def generate(host, body):
        calls.append(host)
        return completion(GOOD)

    result = runtime(config(tmp_path / "db", **limits), generate).extract(
        sample(BIRTH + "\n\n" + BIRTH)
    )
    assert len(calls) == expected
    assert any(r.status != "completed" for r in result.reviews)


def _other_process(db, ready, done):
    cfg = config(db, 1)
    pool = Admission(cfg, Store(cfg), None, lambda: None)
    host, ticket = pool.acquire("review", set())
    ready.set()
    done.wait(8)
    pool.release(host, ticket)


def test_worker_process_exclusion(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    ready, done = ctx.Event(), ctx.Event()
    db = tmp_path / "shared"
    worker = ctx.Process(target=_other_process, args=(db, ready, done))
    worker.start()
    try:
        assert ready.wait(8)
        client = runtime(
            config(db, 1, deadline_seconds=0.15), lambda *_: pytest.fail("double booking")
        )
        assert "Semantic page checkpoint: timeout" in client.extract(sample(BIRTH)).limitations
    finally:
        done.set()
        worker.join(8)
    assert worker.exitcode == 0
    assert runtime(config(db, 1), lambda *_: completion(GOOD)).extract(sample(BIRTH)).facts


def test_config_rejects_duplicate_alias_and_retains_v2():
    assert QwenSettings().semantic_pool is None
    with pytest.raises(ValueError):
        SemanticPool(
            database=Path.cwd() / "state",
            endpoints=[dict(url="http://HOST:80/v1"), dict(url="http://host")],
        )


def test_redis_shared_ownership_and_recovery(monkeypatch):
    fakeredis = pytest.importorskip("fakeredis")
    import redis

    server = fakeredis.FakeServer()
    monkeypatch.setenv("V3_TEST_BROKER", "redis://unused.invalid")
    monkeypatch.setattr(
        redis.Redis,
        "from_url",
        lambda *a, **kw: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    cfg = SemanticPool(redis_env="V3_TEST_BROKER", endpoints=[dict(url="http://model.invalid")])
    first, second = Store(cfg), Store(cfg)
    owner = Admission(cfg, first, None, lambda: None)
    host, ticket = owner.acquire("extract", set())
    assert Admission(cfg, second, None, lambda: None).status()[host]["busy"]
    owner.release(host, ticket)
    assert runtime(cfg, lambda *_: completion(GOOD)).extract(sample(BIRTH)).facts
    assert NAMES[0] not in first.redis.get("semantic:v3:pool")


def test_review_ages_and_expired_owner_cannot_unlock_successor(tmp_path, monkeypatch):
    cfg = config(tmp_path / "db", 1)
    store = Store(cfg)
    owner = Admission(cfg, store, None, lambda: None)
    host, token = owner.acquire("extract", set())
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)

    def claim(ticket, role):
        return store.update("pool", lambda state: owner._claim(state, ticket, role, set()))

    assert claim("review", "review") is None
    now += 0.2
    owner.release(host, token)
    assert claim("new", "extract") is None
    assert claim("review", "review") == (host, False)
    now += 300
    assert claim("next", "extract") == (host, True)
    owner.release(host, "review")
    assert owner.status()[host]["busy"]


def test_reviewer_switch_on_failure_and_preserve_budget(tmp_path):
    hosts = []

    def generate(host, body):
        hosts.append(host)
        if len(hosts) == 1:
            return completion(BAD)
        if len(hosts) == 2:
            return httpx.Response(503)
        return completion(dict(text="1 июля 1900 года", start=BIRTH.index("1 июля")))

    result = runtime(config(tmp_path / "db"), generate).extract(sample(BIRTH))
    assert len(hosts) == 3 and hosts[1] != hosts[2] and result.diagnostics.review_calls == 2
    assert result.facts[0].value.value == "1900-07-01"


def test_reviewer_batch_and_rejected_citation(tmp_path):
    record = " ".join(f"{n} родился {i} июля 1900 года." for i, n in enumerate(NAMES[:3], 1))

    def generate(host, body):
        if len(body["messages"]) == 1:
            return completion(
                reply(*[(i, n, "1900-07-18", None) for i, n in enumerate(NAMES[:3], 1)])
            )
        items = json.loads(body["messages"][-1]["content"].removesuffix("/no_think").strip())[
            "items"
        ]
        assert len(items) == 3 and all(i["text"].count("родился") == 1 for i in items)
        return completion(
            dict(
                decisions=[
                    dict(
                        index=i,
                        text=f"{i + 1} июля 1900 года" if i != 1 else "выдумка",
                        start=item["text"].index(f"{i + 1} июля"),
                    )
                    for i, item in enumerate(items)
                ]
            )
        )

    result = runtime(config(tmp_path / "db"), generate, review=1).extract(sample(record))
    assert [f.value.value for f in result.facts] == ["1900-07-01", "1900-07-03"]
    assert result.diagnostics.review_calls == 1


def test_simultaneous_verification_and_extraction(tmp_path):
    reviewed = Event()

    def generate(host, body):
        if len(body["messages"]) > 1:
            reviewed.set()
            return completion(dict(text="1 июля 1900 года", start=BIRTH.index("1 июля")))
        if "другой" in body["messages"][0]["content"]:
            assert reviewed.wait(3)
            return completion(GOOD)
        return completion(BAD)

    result = runtime(config(tmp_path / "db"), generate).extract(
        sample(BIRTH + "\n\n" + BIRTH + " Это другой человек.")
    )
    assert result.diagnostics.review_calls == 1 and len(result.facts) == 2


def test_v2_checkpoint_reverified_without_generation(tmp_path):
    case = json.loads(
        (Path(__file__).parent / "fixtures/semantic-research.json").read_text(encoding="utf-8")
    )["control"]
    client = QwenClient(QwenSettings(url="http://local.invalid"), transport=replay_transport(case))
    old = SemanticExtractor(client).extract(sample(case["gold"]["text"]))
    provider = runtime(config(tmp_path / "db"), lambda *_: pytest.fail("unexpected generation"))
    provider.resume_from = old
    result = provider.extract(old.request)
    assert result.facts == old.facts and result.mentions == old.mentions
    assert not result.diagnostics.total_generation_calls


def test_generation_limit_splits_at_paragraphs(tmp_path):
    sources = []

    def generate(host, body):
        source = body["messages"][0]["content"].removeprefix(PROMPT)
        sources.append(source)
        return completion(GOOD, reason="length" if len(sources) == 1 else "stop")

    result = runtime(config(tmp_path / "db"), generate, tokenize=lambda _: 64).extract(
        sample(BIRTH + "\n\n" + BIRTH)
    )
    assert len(sources) == 3 and {s.strip() for s in sources[1:]} == {BIRTH}
    assert result.diagnostics.termination_counts["generation_limit"] == 1
    assert len(result.mentions) == len(result.facts) == 1


def test_denial_and_uncertainty_never_trigger_review(tmp_path):
    for text in [BIRTH.replace("родился", "не родился"), "Возможно, " + BIRTH]:
        result = runtime(config(tmp_path / "db"), lambda *_: completion(GOOD)).extract(sample(text))
        assert not result.facts and result.diagnostics.review_calls == 0


def test_reported_server_context_and_individual_profiles(tmp_path):
    paths = []

    def handle(req):
        paths.append(req.url.path)
        if req.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 2048}})
        body = json.loads(req.content)
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": body["messages"][0]["content"]})
        if req.url.path == "/tokenize":
            source = body["content"].removeprefix(PROMPT)
            return httpx.Response(
                200, json={"tokens": [0] * (1800 if source.count("родился") == 2 else 50)}
            )
        assert body["model"] == "local" and body["max_tokens"] == 384
        return completion(GOOD)

    settings = QwenSettings(
        semantic_pool=dict(
            database=tmp_path / "shared",
            endpoints=[
                dict(
                    url="http://a.invalid",
                    model="local",
                    context_tokens=65536,
                    max_tokens=384,
                    discover_context=True,
                )
            ],
        )
    )
    provider = SemanticExtractor(QwenClient(settings, transport=httpx.MockTransport(handle)))
    result = provider.extract(sample(BIRTH + "\n\n" + BIRTH))
    assert paths.count("/props") == 3 and paths.count("/v1/chat/completions") == 2
    assert len(result.facts) == 1


def test_review_does_not_spend_quota_when_page_budget_prevents_send(tmp_path):
    result = runtime(config(tmp_path / "db", max_calls=1), lambda *_: completion(BAD)).extract(
        sample(BIRTH)
    )
    assert result.diagnostics.review_calls == 0 and result.diagnostics.total_generation_calls == 1
    assert not result.facts and result.reviews[0].semantic_window.phase == "review_pending"


def test_repeated_delivery_fences_old_checkpoint(tmp_path):
    from genealogy_extraction.qwen import QwenUnavailable
    from genealogy_extraction.semantic_pool import PoolClient
    from genealogy_extraction.semantic_scheduler import Journal

    pool = PoolClient(runtime(config(tmp_path / "db"), lambda *_: completion(GOOD)))
    earlier, later = Journal(pool, sample(BIRTH)), Journal(pool, sample(BIRTH))
    earlier.load()
    later.load()
    with pytest.raises(QwenUnavailable):
        earlier.save({})
    later.save(None)


def test_pending_review_checkpoint_preserves_grounded_facts(tmp_path):
    record = BIRTH + " " + NAMES[1] + " родился 2 августа 1930 года."
    checkpoints = []

    def generate(host, body):
        if len(body["messages"]) == 1:
            return completion(
                reply((1, NAMES[0], "1900-07-09", None), (2, NAMES[1], "1930-08-02", None))
            )
        time.sleep(0.15)
        return completion(dict(text="1 июля 1900 года", start=BIRTH.index("1 июля")))

    provider = runtime(config(tmp_path / "db"), generate)
    provider.checkpoint_observer = checkpoints.append
    result = provider.extract(sample(record))
    interim = next(r for r in checkpoints if r.reviews[0].termination_reason == "review_cancelled")
    assert len(interim.mentions) == 2 and len(interim.facts) == 1
    assert interim.facts[0].value.value == "1930-08-02"
    assert len(result.facts) == 2 and len(interim.facts) == 1
