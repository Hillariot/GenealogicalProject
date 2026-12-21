"""Opt-in replay. Only hashes, record numbers and expected roles live in Git."""

import os
import re
from pathlib import Path

import pytest
from genealogy_extraction.semantic import verified_semantic_relations

SOURCE_SHA256 = "d529eff00d06010f9a20687787ae25f68ddb32db40f35e5b676c7e9913e7b334"
EXPORT_SHA256 = "bd6792b6cf6166b59ac5ba7fa615c7c5873f4423d11c89b90c82f7b18c05d45a"


def test_recheck_exported_windows(monkeypatch):
    if not os.getenv("SEMANTIC_REPLAY_SOURCE") or not os.getenv("SEMANTIC_REPLAY_EXPORT"):
        pytest.skip("Private stress replay files not configured")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from replay_units import load, replay

    req, states = load(
        Path(os.environ["SEMANTIC_REPLAY_SOURCE"]),
        Path(os.environ["SEMANTIC_REPLAY_EXPORT"]),
        SOURCE_SHA256,
        EXPORT_SHA256,
    )
    before, _, old = replay(req, states, "2")
    assert not old
    assert [w["issues"] for w in before["windows"]] == [{"absent": n} for n in (53, 53, 105, 32)]
    after, people, facts = replay(req, states, "3")
    assert [w["accepted"] for w in after["windows"]] == [21, 19, 41, 11]
    assert len(people) == 120

    # Independently labelled records. Extract only literal participant positions
    # and explicitly dated marriage values, never model IDs or model roles.
    dated = {9, 10, 11, 15, 21, 27, 33, 36}
    certificates = {2, 16, 30, 32, 37, 42}
    excluded = {14, 38, 39}  # two dissolutions and unrelated correspondence
    expected = set()
    for match in re.finditer(r"Запись (\d+)\. ([^\n]+)", req.text[:8402]):
        n = int(match[1])
        if n in excluded:
            continue
        starts = [
            match.start() + m.start()
            for m in re.finditer(
                r"[А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+ \(\d{4}-\d\d-\d\d\)", match[0]
            )
        ]
        if n in dated | certificates:
            a, b = starts
            expected.add(("spouse", a, b, None))
            if n in dated:
                date = re.search(r"\d{4}-\d\d-\d\d", match[0])[0]
                expected.add(("marriage_date", a, b, date))
        else:
            assert len(starts) >= 3
            expected.update(("parent", c, p, None) for c in starts[2:] for p in starts[:2])
    actual = set()
    for f, span in facts.values():
        a, b = [people[mid][1].start for mid in f.depends_on_ids[1:]]
        assert span.start <= min(a, b) <= max(a, b) < span.end
        if f.predicate != "parent":
            a, b = sorted((a, b))
        actual.add((f.predicate, a, b, f.value.value if f.predicate == "marriage_date" else None))
    assert len(facts) == len(expected) == 92
    assert actual == expected
    verified = verified_semantic_relations(
        req,
        [s.model_copy(update={"version": "3"}) for s in states],
        {k: p for k, (p, _) in people.items()},
        {k: f for k, (f, _) in facts.items()},
        {k: v for k, (_, v) in {**people, **facts}.items()},
    )
    assert verified.keys() == facts.keys()
