"""Offline failure injection for v3.2."""

import json
import time
from threading import Event

import httpx
import pytest
from genealogy_extraction.qwen import QwenClient, QwenSettings
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_contract import PROMPT
from test_semantic import FAMILY, completion, reply, sample
from test_semantic_scheduler import BIRTH, GOOD, config, runtime


@pytest.mark.parametrize("failure", ["invalid", "schema", "connect", 408, 429, 500, 502, 503, 504])
def test_failover(tmp_path, failure):
    calls = []
    probes = []

    def generate(host, body):
        calls.append(host)
        if len(calls) > 1:
            return completion(GOOD)
        if failure == "connect":
            raise httpx.ConnectError(BIRTH)
        if failure == "schema":
            return completion({"secret": BIRTH})
        if failure == "invalid":
            return completion(BIRTH)
        return httpx.Response(failure, text=BIRTH)

    result = runtime(
        config(tmp_path / "db", cooldown_seconds=0.01),
        generate,
        slots=lambda: probes.append(1) or False,
    ).extract(sample(BIRTH))
    d = result.diagnostics
    assert len(result.facts) == 1 and d.semantic_covered_chars == len(BIRTH)
    assert len(calls) == len(set(calls)) == 2
    assert bool(probes) == (failure in (408, 502, 504))
    first, second = d.semantic_attempts
    assert first["stage"] == {"invalid": "parsing", "schema": "schema_validation"}.get(
        failure, "/v1/chat/completions"
    )
    if isinstance(failure, int):
        assert first["http_status"] == failure
    if failure == "schema":
        assert first["schema_errors"]
        assert all(set(error) == {"path", "code"} for error in first["schema_errors"])
    assert second["attempt"] == 2 and second["retry_reason"] == first["outcome"]
    assert second["outcome"] == "success"
    report = json.dumps(d.semantic_attempts, ensure_ascii=False)
    assert BIRTH not in report and "secret" not in report and "invalid/" not in report


def test_dirty_operation_cannot_escape_to_other_endpoint(tmp_path):
    cfg = config(tmp_path / "db", cooldown_seconds=0.01)
    calls = []

    def generate(host, body):
        calls.append(host)
        raise httpx.ReadTimeout("secret")

    for _ in range(2):
        result = runtime(cfg, generate, slots=lambda: True).extract(sample(BIRTH))
        assert not result.facts and result.diagnostics.reason_counts["unavailable"] == 1
    assert len(calls) == 1


def test_repeated_bad_json_does_not_split(tmp_path):
    source = BIRTH + "\n\n" + BIRTH
    prompts = []

    def generate(host, body):
        prompts.append(body["messages"][0]["content"])
        return completion("{")

    dresult = runtime(config(tmp_path / "db"), generate, tokenize=lambda _: 50).extract(
        sample(source)
    )
    d = dresult.diagnostics
    assert prompts[0] == PROMPT + source and prompts[1].startswith(prompts[0] + "\n")
    assert d.semantic_covered_chars == 0 and d.total_generation_calls == 2
    assert len(dresult.reviews) == 1 and dresult.reviews[0].termination_reason == "invalid_output"


def test_schema_diagnostics_do_not_serialize_response_values(tmp_path):
    private_name = "private source value"
    answer = reply((1, private_name, "1900-07-01", None), parents=[[1, 2]])
    result = runtime(config(tmp_path / "db", 1), lambda *_: completion(answer)).extract(
        sample(BIRTH)
    )
    attempts = result.diagnostics.semantic_attempts
    assert len(attempts) == 2
    assert all(
        t["schema_errors"] == [{"path": "parents.0.1", "code": "semantic_relation_id"}]
        for t in attempts
    )
    assert private_name not in json.dumps(attempts)
    assert not result.facts


def test_bad_host_does_not_consume_retry_while_sibling_busy(tmp_path):
    calls = []
    busy = Event()

    def generate(host, body):
        calls.append(host)
        if len(calls) == 1:
            assert busy.wait(2)
            return completion("{")
        busy.set()
        time.sleep(0.04)
        return completion(GOOD)

    result = runtime(config(tmp_path / "db"), generate).extract(sample(BIRTH + "\n\n" + BIRTH))
    assert len(calls) == 3 and calls[0] != calls[1] == calls[2], (
        result.diagnostics.semantic_attempts
    )
    assert len(result.facts) == 1


@pytest.mark.parametrize("limit", [1, 2])
def test_exhaustion(tmp_path, limit):
    result = runtime(config(tmp_path / "db", max_calls=limit), lambda *_: completion("{")).extract(
        sample(BIRTH)
    )
    assert result.diagnostics.total_generation_calls == limit
    assert result.reviews[0].termination_reason == "invalid_output"


def test_deadline_partial(tmp_path):
    def generate(host, body):
        time.sleep(0.25)
        return completion(GOOD)

    result = runtime(config(tmp_path / "db", deadline_seconds=0.08), generate).extract(
        sample(BIRTH)
    )
    assert not result.facts and not result.diagnostics.semantic_covered_chars
    assert any("timeout" in s for s in result.limitations)
    assert result.diagnostics.reason_counts["timeout"] == 1


def test_expired_fence_rejects_late_success(tmp_path):
    from genealogy_extraction.semantic_queue import Store

    cfg = config(tmp_path / "db")
    store = Store(cfg)

    def generate(host, body):
        def expire(state):
            for slot in state["slots"].values():
                if slot.get("owner"):
                    slot["until"] = 0

        store.update("pool", expire)
        return completion(GOOD)

    result = runtime(cfg, generate).extract(sample(BIRTH))
    assert not result.facts
    assert result.diagnostics.semantic_attempts[0]["outcome"] == "ownership_lost"
    assert result.diagnostics.total_generation_calls == 1


def test_metadata_cache_and_gauges(tmp_path):
    cfg = config(tmp_path / "db", 1, metadata_ttl_seconds=30)
    profile = cfg.endpoints[0].model_copy(update=dict(context_tokens=65536, discover_context=True))
    cfg = cfg.model_copy(update=dict(endpoints=(profile,)))
    paths = []

    def handle(req):
        paths.append(req.url.path)
        if paths[-1] == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 65536}})
        if paths[-1] == "/apply-template":
            return httpx.Response(200, json={"prompt": "x"})
        if paths[-1] == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 70})
        return completion("{" if paths.count(paths[-1]) == 1 else GOOD)

    provider = SemanticExtractor(
        QwenClient(QwenSettings(semantic_pool=cfg), transport=httpx.MockTransport(handle))
    )
    d = provider.extract(sample(BIRTH)).diagnostics
    assert paths.count("/props") == 1 and paths.count("/tokenize") == 2
    m = d.semantic_stages["endpoint_0"]
    s = d.semantic_stages["scheduler"]
    assert m["context_limit"] == 65536 and m["preflight_tokens"] == 70
    assert m["generation_calls"] == 2 and m["metadata_hits"] == m["retries"] == 1
    assert s["peak_parallelism"] == s["peak_allocated"] == 1
    assert s["reserved_tokens"] == 2 * (70 + 512 + len(BIRTH) // 4)
    assert s["utilization"] == pytest.approx(m["execution_seconds"] / s["seconds"])
    assert 0 < d.total_generation_seconds + d.total_preflight_seconds <= s["execution_seconds"]
    assert "/props" in d.semantic_attempts[0]["durations"]


def test_explicit_marriage_without_model_edge(tmp_path):
    a, b, *_ = FAMILY
    answer = reply((1, a, None, None), (2, b, None, None))
    for verb, count in [("поженились", 2), ("не поженились", 0)]:
        text = f"{a} и {b} {verb} 12 мая 1900 года."
        result = runtime(config(tmp_path / "db"), lambda *_: completion(answer)).extract(
            sample(text)
        )
        assert len(result.facts) == count
        assert result.diagnostics.review_calls == 0


def test_missing_family_members_require_independent_evidence(tmp_path):
    a, b, c, d = FAMILY
    text = (
        f"{a} и {b} поженились 12 мая 1900 года. {b} родилась 4 марта 1880 года. "
        f"У них родились сын {d} — 3 мая 1901 года, и дочь {c} — 4 мая 1902 года. "
        f"Родители обоих: {a} и {b}."
    )
    answer = reply((1, a, None, None))
    result = runtime(config(tmp_path / "db"), lambda *_: completion(answer)).extract(sample(text))
    assert len(result.mentions) == 4
    assert len(result.facts) == 9
    assert all(ref.quote in text for fact in result.facts for ref in fact.source_refs)
    uncertain = f"{a} и {b} не поженились 12 мая 1900 года. {b} родилась 4 марта 1880 года."
    rejected = runtime(config(tmp_path / "db"), lambda *_: completion(answer)).extract(
        sample(uncertain)
    )
    assert len(rejected.mentions) == 1 and not rejected.facts


def test_permanent_failure_preserves_completed_sibling(tmp_path):
    calls = []

    def generate(host, body):
        source = body["messages"][0]["content"].removeprefix(PROMPT)
        calls.append(source)
        return httpx.Response(503) if "ошибка" in source else completion(GOOD)

    cfg = config(tmp_path / "db", cooldown_seconds=0.01)
    request = sample(BIRTH + "\n\nошибка.")
    partial = runtime(cfg, generate).extract(request)
    assert len(partial.facts) == 1 and partial.diagnostics.reason_counts["unavailable"] == 1
    assert calls.count("ошибка.") == 2
    resumed = runtime(cfg, lambda h, body: completion(reply()))
    resumed.resume_from = partial
    done = resumed.extract(request)
    assert done.diagnostics.total_generation_calls == 1
    assert done.facts == partial.facts
    assert done.diagnostics.semantic_covered_chars == len(request.text)


@pytest.mark.parametrize("path", ["/props", "/apply-template", "/tokenize"])
def test_preflight_reset_has_distinct_stage(tmp_path, path):
    cfg = config(tmp_path / "db")
    cfg = cfg.model_copy(
        update=dict(
            endpoints=tuple(p.model_copy(update=dict(discover_context=True)) for p in cfg.endpoints)
        )
    )
    failed = []

    def handle(req):
        if req.url.path == path and not failed:
            failed.append(req.url.host)
            raise httpx.ReadTimeout("secret")
        if req.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 4096}})
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "x"})
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        return completion(GOOD)

    provider = SemanticExtractor(
        QwenClient(QwenSettings(semantic_pool=cfg), transport=httpx.MockTransport(handle))
    )
    d = provider.extract(sample(BIRTH)).diagnostics
    failure, success = d.semantic_attempts
    assert failure["stage"] == path and failure["exception"] == "ReadTimeout"
    assert failure["generation"] == "not_started" and success["outcome"] == "success"
    assert d.total_generation_calls == 1
