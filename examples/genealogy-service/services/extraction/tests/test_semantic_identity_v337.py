"""Named wire references, source-grounded additions and restart acceptance."""

import pytest
from genealogy_extraction.semantic_benchmark import Rows, score, score_graph
from genealogy_extraction.semantic_wire import normalize
from test_semantic import PEOPLE, SOURCE, completion, reply, sample
from test_semantic_resume import Memory
from test_semantic_scheduler import NAMES, config, runtime


def named(people=(), parents=(), marriages=(), surname_changes=()):
    return dict(
        people=[list(row) for row in people],
        parents=[list(row) for row in parents],
        marriages=[list(row) for row in marriages],
        surname_changes=[list(row) for row in surname_changes],
    )


def test_application_ids_and_independent_rows():
    a, b = PEOPLE[:2]
    answer, errors, issues = normalize(
        named(
            [[a, "1860-05-06", None]],
            parents=[[a, "Нет такого человека"], [a, 42], [a]],
            marriages=[[a, b, "1880-04-04"]],
        ),
        SOURCE,
    )
    assert answer.people == [[1, a, "1860-05-06", None], [2, b, None, None]]
    assert answer.marriages == [[1, 2, "1880-04-04"]]
    assert not answer.parents and not errors
    assert {(i.code, i.path) for i in issues} == {
        ("unknown_participant", "parents.0.1"),
        ("invalid_reference", "parents.1.1"),
        ("schema_violation", "parents.2"),
    }
    legacy, _, _ = normalize(
        reply([701, a, None, None], [900, b, None, None], marriages=[[701, 900, None]]), SOURCE
    )
    assert legacy.people == [[1, a, None, None], [2, b, None, None]]
    assert legacy.marriages == [[1, 2, None]]


def test_homonyms_are_not_resolved_by_table_order(tmp_path):
    a, b = PEOPLE[:2]
    text = f"{a} родился 6 мая 1860 года. Другой {a} родился 5 мая 1880 года. {b} — дочь одного из них."
    payload = named(
        [[a, "1860-05-06", None], [a, "1880-05-05", None], [b, None, None]], parents=[[b, a]]
    )
    result = runtime(
        config(tmp_path / "store", 1), lambda *_: completion(payload), review=0
    ).extract(sample(text))
    assert not any(f.predicate == "parent" for f in result.facts)
    assert result.reviews[0].status == "partial"
    assert result.diagnostics.reason_counts["ambiguous_participant"] == 1
    assert result.diagnostics.semantic_covered_chars == 0


def test_named_bad_optional_values_preserve_independent_claims():
    a, b = PEOPLE[:2]
    answer, errors, issues = normalize(
        named([[a, "1860-02-31", None], [b, None, None]], marriages=[[a, b, "bad date"]]),
        SOURCE,
    )
    assert answer.people == [[1, a, None, None], [2, b, None, None]]
    assert answer.marriages == [[1, 2, None]]
    assert not errors
    assert {(i.code, i.path) for i in issues} == {
        ("schema_violation", "people.0.1"),
        ("schema_violation", "marriages.0.2"),
    }


def test_explicit_artifact_resume_without_pool():
    from test_semantic import extractor

    a, b = PEOPLE[:2]
    initial = reply([78, a, None, None], marriages=[[78, 999, None]])
    correction = named([[a, "1860-05-06", None], [b, None, None]], marriages=[[a, b, "1880-04-04"]])
    answers = iter([initial, correction])
    provider, calls = extractor(lambda _: completion(next(answers)), review_max_calls=0)
    prior = provider.extract(sample(SOURCE))
    assert prior.reviews[0].status == "partial"
    provider.resume_from = prior
    result = provider.extract(sample(SOURCE))
    assert len(calls) == 2 and result.diagnostics.semantic_covered_chars == len(SOURCE)
    assert all(fact in result.facts for fact in prior.facts)
    assert {fact.predicate for fact in result.facts} == {"birth_date", "spouse", "marriage_date"}


def test_production_shape_wrong_field_string_repair_then_named_recovery(tmp_path):
    a, b = PEOPLE[:2]
    lengths = (1300, 1300, 1302)
    prefix = ""
    for name, length in zip(NAMES[:3], lengths, strict=True):
        body = f"{name} родился 1 июля 1900 года."
        prefix += body + " " * (length - len(body) - 2) + "\n\n"
    text = prefix + SOURCE + " " * (1281 - len(SOURCE))
    cfg = config(tmp_path / "store", 1, retries=0, window_max_chars=1400)
    calls = []

    def run(epoch):
        def generate(_, body):
            prompt = body["messages"][0]["content"]
            calls.append(prompt)
            if a in prompt:
                if epoch == 0:
                    return completion(reply([9, a, "1860-05-06", None], marriages=[[9, 999, None]]))
                if epoch == 1:
                    # The prior v3.3.6 server response used parents instead of
                    # marriages and mixed textual/numeric references.
                    return completion(
                        {
                            "repairs": [
                                {"path": "parents.0", "row": ["1", "99"]},
                                {"path": "parents.1", "row": [a, "99"]},
                            ]
                        }
                    )
                return completion(
                    named(
                        [[a, "1860-05-06", None], [b, None, None]], marriages=[[a, b, "1880-04-04"]]
                    )
                )
            for name in NAMES[:3]:
                if name in prompt:
                    return completion(named([[name, "1900-07-01", None]]))
            pytest.fail("Unexpected window")

        provider = runtime(cfg, generate, tokenize=lambda _: 100, review=0)
        provider.semantic_store = Memory(cfg)
        provider.semantic_store.retry_epoch = epoch
        return provider.extract(sample(text))

    initial = run(0)
    assert len(text) == 5183 and len(calls) == 4
    assert initial.diagnostics.semantic_covered_chars == 3902
    assert len(initial.reviews[-1].semantic_window.candidates["people"]) == 1
    failed = run(1)
    assert len(calls) == 5 and failed.facts == initial.facts
    assert failed.diagnostics.semantic_covered_chars == 3902
    assert not any(f.predicate == "parent" for f in failed.facts)
    assert run(1).facts == failed.facts and len(calls) == 5
    result = run(2)
    assert len(calls) == 6 and result.diagnostics.semantic_covered_chars == 5183
    assert result.diagnostics.semantic_stages["checkpoint"]["restored_completed"] == 3
    assert {f.id: f for f in initial.facts}.items() <= {f.id: f for f in result.facts}.items()
    assert sum(f.predicate == "spouse" for f in result.facts) == 1
    assert not any(f.predicate == "parent" for f in result.facts)
    assert run(2).facts == result.facts and len(calls) == 6


def test_named_10672_character_gold(tmp_path):
    surnames = (
        "Сомовы",
        "Литвиновы",
        "Жуковы",
        "Мироновы",
        "Галкины",
        "Нестеровы",
        "Орловы",
        "Волковы",
    )
    people, parents, marriages, windows = [], [], [], []
    for surname in surnames:
        male, female = surname[:-1], surname[:-1] + "а"
        a = f"Пётр Иванович {male}"
        b = f"Анна Львовна {female}"
        c = f"Сергей Петрович {male}"
        d = f"Дарья Петровна {female}"
        body = f"17 марта 1922 года {a} и {b} обвенчались. Их дети: {c} и {d}."
        rows = [[a, None, None], [b, None, None], [c, None, None], [d, None, None]]
        links = [[c, a], [c, b], [d, a], [d, b]]
        index = len(people) + 1
        people.extend(rows)
        parents.extend(
            [[index + 2, index], [index + 2, index + 1], [index + 3, index], [index + 3, index + 1]]
        )
        marriages.append([index, index + 1, "1922-03-17"])
        windows.append(
            (
                body + " " * (1334 - len(body) - 2) + "\n\n",
                named(rows, links, [[a, b, "1922-03-17"]]),
            )
        )
    text = "".join(body for body, _ in windows)
    gold = dict(people=people, parents=parents, marriages=marriages, surname_changes=[], text=text)

    def generate(_, body):
        prompt = body["messages"][0]["content"]
        matches = [answer for window, answer in windows if window in prompt]
        assert len(matches) == 1
        return completion(matches[0])

    provider = runtime(
        config(tmp_path / "store", 1, window_max_chars=1400),
        generate,
        review=0,
        tokenize=lambda _: 100,
    )
    result = provider.extract(sample(text))
    rows = Rows()
    rows.projected(result)
    assert len(text) == 10672
    assert result.diagnostics.semantic_covered_chars == len(text)
    assert result.diagnostics.total_generation_calls == 8
    for metrics in (score(rows, gold)["categories"], score_graph(result, gold)["graph"]):
        assert all(m["fp"] == m["fn"] == 0 for m in metrics.values())


def test_server_runner_reuses_private_snapshot_and_never_completes_siblings_again(
    tmp_path, monkeypatch
):
    import json
    from pathlib import Path
    from types import SimpleNamespace

    import httpx
    from genealogy_extraction.qwen import QwenClient

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import verify_semantic_v337_server as probe

    a, b = PEOPLE[:2]
    parts = []
    for name, length in zip(NAMES[:3], (1300, 1300, 1302), strict=True):
        body = f"{name} родился 1 июля 1900 года."
        parts.append(body + " " * (length - len(body) - 2) + "\n\n")
    text = "".join(parts) + SOURCE + " " * (1281 - len(SOURCE))
    request = sample(text)
    cfg = config(tmp_path / "initial", 2, retries=0, window_max_chars=1400)
    cfg = cfg.model_copy(
        update={
            "endpoints": tuple(
                profile.model_copy(update={"url": f"http://fixture-{i}.invalid:{port}"})
                for i, (profile, port) in enumerate(zip(cfg.endpoints, (18183, 18184), strict=True))
            )
        }
    )

    def initial(_, body):
        prompt = body["messages"][0]["content"]
        if a in prompt:
            return completion(reply([1, a, "1860-05-06", None], marriages=[[1, 999, None]]))
        name = next(name for name in NAMES[:3] if name in prompt)
        return completion(named([[name, "1900-07-01", None]]))

    provider = runtime(cfg, initial, review=0, tokenize=lambda _: 100)
    store = provider.semantic_store = Memory(cfg)
    first = provider.extract(request)
    assert first.diagnostics.semantic_covered_chars == 3902
    record = store.update(store.key, lambda state: state)
    path = tmp_path / "snapshot.json"
    path.write_text(
        json.dumps(
            {
                "qwen": provider.client.settings.model_dump(mode="json"),
                "target": {
                    "request": request.model_dump(mode="json"),
                    "journal": dict(
                        fingerprint=store.key,
                        rows=record["rows"],
                        plan=record["plan"],
                        calls=4,
                        tokens=8592,
                        retry_epoch=0,
                        splits=0,
                        cycles=1,
                        stalls=0,
                    ),
                },
                "reference": None,
            }
        ),
        encoding="utf-8",
    )
    calls = []

    def generate(req):
        body = json.loads(req.content)
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": body["messages"][0]["content"]})
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 100})
        calls.append(body["messages"][0]["content"])
        assert not any(name in calls[-1] for name in NAMES[:3])
        return completion(
            named([[a, "1860-05-06", None], [b, None, None]], marriages=[[a, b, "1880-04-04"]])
        )

    monkeypatch.setattr(
        probe,
        "QwenClient",
        lambda settings, **_: QwenClient(settings, transport=httpx.MockTransport(generate)),
    )
    args = SimpleNamespace(
        snapshot=path,
        phase="recover-window",
        private_dir=tmp_path,
        gold=None,
        max_calls=16,
        max_tokens=200000,
        max_cycles=4,
        deadline=300,
        schema=False,
        capture=None,
        capture_ttl=3600,
    )
    report = probe.run(args)
    assert len(calls) == 1 and report["covered"] == 5183
    assert report["new_generations"] == 1 and report["restored_completed"] == 3
    assert report["copy"]["same_fingerprint"] and report["copy"]["completed_sibling_rows_unchanged"]
    assert report["copy"]["previous_facts"] == report["copy"]["confirmed_facts_preserved"]
    assert report["technical_acceptance"] and not report["acceptance"]
