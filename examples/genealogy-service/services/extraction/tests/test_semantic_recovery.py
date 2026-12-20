"""Source-only recovery, replay, and bounded review failures."""

import pytest
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.semantic import Window
from genealogy_extraction.semantic_contract import PROMPT
from genealogy_extraction.semantic_scheduler import plan
from genealogy_matching.relationships import context_from_extraction, extract_direct_evidence
from test_semantic import FAMILY, completion, extractor, reply, sample
from test_semantic_scheduler import BAD, BIRTH, config, runtime


def test_local_duplicate_rebinds_every_role_and_replays(tmp_path):
    a, b, c, _ = FAMILY
    text = f"{a} и {b} поженились 12 мая 1900 года. Их дочь {c}, родившаяся 4 мая 1901 года."
    answer = reply(
        (8, a, None, None),
        (4, a, None, None),
        (3, b, None, None),
        (2, c, None, None),
        (7, c, "1901-05-04", None),
        parents=[(2, 8), (7, 3)],
        marriages=[(4, 3, "1900-05-12")],
    )
    pool = config(tmp_path / "pool")
    result = runtime(pool, lambda *_: completion(answer)).extract(sample(text))
    assert len(result.mentions) == 3 and len(result.facts) == 5
    assert result.diagnostics.duplicates == 2
    assert result.diagnostics.total_generation_calls == 1
    for d in result.diagnostics.semantic_decisions:
        assert d["reason"] == "shared_source_anchor"
        assert text[slice(*d["spans"][0])] in (a, c)
    assert len(result.reviews[0].semantic_window.candidates["people"]) == 5
    worker = runtime(pool, lambda *_: pytest.fail("unexpected generation"))
    worker.resume_from = ExtractionResult.model_validate_json(result.model_dump_json())
    again = worker.extract(result.request)
    assert (again.mentions, again.facts, again.spans) == (
        result.mentions,
        result.facts,
        result.spans,
    )
    links = extract_direct_evidence(context_from_extraction(again)).proposals
    assert len(links) == 3
    assert all(r.quote == text[r.start : r.end] for link in links for r in link.source_refs)


@pytest.mark.parametrize("separator", [" ", "\n\n", " Другой ", " Его полный тёзка "])
def test_same_name_and_birth_are_not_a_local_equivalence(separator):
    a, b, c, _ = FAMILY
    text = f"{a} родился 1 мая 1900 года. Его отец — {b}.{separator}{a} родился 1 мая 1900 года. Его отец — {c}."
    answer = reply(
        (1, a, "1900-05-01", None),
        (2, a, "1900-05-01", None),
        (3, b, None, None),
        (4, c, None, None),
        parents=[(1, 3), (2, 4)],
    )
    result = extractor(lambda _: completion(answer))[0].extract(sample(text))
    assert not result.diagnostics.duplicates and not result.facts


def test_explicit_alias_and_false_parent():
    a, b, c, d = FAMILY
    married = b.rsplit(" ", 1)[0] + " Лапина"
    text = f"{married} (в девичестве Маслова) родилась 2 мая 1900 года. {b} — мать {c}. Свидетель — {d}."
    answer = reply(
        (1, married, None, None),
        (2, b, "1900-05-02", None),
        (3, c, None, None),
        (4, d, None, None),
        parents=[(3, 2), (4, 1)],
    )
    result = extractor(lambda _: completion(answer))[0].extract(sample(text))
    assert result.diagnostics.duplicates == 1
    assert [f.predicate for f in result.facts] == ["birth_date", "parent"]
    assert result.facts[-1].source_refs[0].quote.startswith(married)


def test_missing_dated_children_require_an_asserted_pair():
    a, b, c, d = FAMILY
    answer = reply((1, a, None, None), (2, b, None, None))
    for intro, expected in [(f"Родители: {a} и {b}.", 6), (f"Возможно, родители: {a} и {b}.", 0)]:
        text = f"{intro} Дети: {c}, родившаяся 3 мая 1930 года, и {d}, родившийся 4 мая 1932 года."
        result = extractor(lambda _: completion(answer))[0].extract(sample(text))
        assert len(result.facts) == expected
        assert len(result.mentions) == (4 if expected else 2)


@pytest.mark.parametrize("role, merges", [("первого", 1), ("второго", 0)])
def test_ordered_child_continuation_requires_matching_source_role(role, merges):
    a, b, c, d = FAMILY
    spouse = "Софья Борисовна Петина"
    text = (
        f"Родители: {a} и {b}. Дети: {d}, родившийся 4 мая 1900 года.\n\n"
        f"Семья {role} сына. {d} и {spouse} поженились. Их дочь {c}. Родители: {d} и {spouse}."
    )
    answer = reply(
        (1, a, None, None),
        (2, b, None, None),
        (3, d, "1900-05-04", None),
        (4, d, "1900-05-04", None),
        (5, spouse, None, None),
        (6, c, None, None),
        parents=[(3, 1), (3, 2), (6, 4), (6, 5)],
        marriages=[(4, 5, None)],
    )
    result = extractor(lambda _: completion(answer))[0].extract(sample(text))
    assert result.diagnostics.duplicates == merges
    if merges:
        assert len(result.facts) == 6
    else:
        assert not any(m.name.value == d for m in result.mentions)


@pytest.mark.parametrize(
    ("payload", "finish", "reason"),
    [
        ("{", "length", "review_truncated"),
        ("{", "stop", "review_json_error"),
        ({"start": 0}, "stop", "review_schema_error"),
        ('{"text":null,"start":null,"start":3}', "stop", "review_json_error"),
    ],
)
@pytest.mark.parametrize("recover", [True, False])
def test_review_failure_and_bounded_retry(tmp_path, payload, finish, reason, recover):
    calls = []

    def generate(host, body):
        calls.append(body["max_tokens"])
        if len(calls) == 1:
            return completion(BAD)
        if recover and len(calls) == 3:
            return completion(dict(text="1 июля 1900 года", start=BIRTH.index("1 июля")))
        return completion(payload, finish)

    result = runtime(config(tmp_path / "db"), generate).extract(sample(BIRTH))
    assert calls[1:] == [192, 384]
    assert result.diagnostics.termination_counts[reason] == (1 if recover else 2)
    assert result.diagnostics.review_calls == 2
    assert bool(result.facts) == recover
    assert result.reviews[0].status == ("completed" if recover else "partial")
    if not recover:
        assert result.reviews[0].termination_reason == reason
        assert result.reviews[0].semantic_window.checked == []
        resumed = runtime(
            config(tmp_path / "db"), lambda *_: completion(dict(text=None, start=None))
        )
        retry = resumed.extract(sample(BIRTH))
        assert retry.diagnostics.total_generation_calls == retry.diagnostics.review_calls == 1
        assert not retry.facts


def test_explicit_target_is_independent_of_output_and_preserves_family(tmp_path):
    a, b, c, _ = FAMILY
    text = f"Супруги — {a} и {b}. Их дочь {c}."
    cfg = config(tmp_path / "db", window_max_chars=2048)
    sources = []

    def generate(host, body):
        assert body["max_tokens"] == 2048
        source = body["messages"][0]["content"].removeprefix(PROMPT)
        sources.append(source)
        if len(sources) == 1:
            return completion("{", "length")
        people = [(1, a, None, None), (2, b, None, None)]
        if c in source:
            assert a in source and b in source
            people.append((3, c, None, None))
        return completion(reply(*people, marriages=[(1, 2, None)]))

    result = runtime(cfg, generate).extract(sample(text))
    assert len(sources) == 3 and len(result.facts) == 3
    long = "\n\n".join([text] * 60)
    windows = [Window(0, len(long))]
    assert list(plan(long, windows, cfg.endpoints, 2048)) == list(plan(long, windows, [], 2048))
