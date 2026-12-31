"""Simulate upgrades at packet and projection checkpoints."""

import pytest
from genealogy_extraction import compatibility
from genealogy_extraction.semantic_resume import ContinueSemantic
from test_semantic_coverage import LINK, PAIR
from test_semantic_resume import Memory
from test_semantic_scheduler import config
from test_semantic_v41 import run

LF = "53221615b854dae2bee064337e8b681ed2a605cfea032c956f5e27b9f1a4aad4"
CRLF = "842622608d1e4e429adf1820088a35641e541f947153ba6d0209d5fc93f0cb35"


class Previous(Memory):
    def open(self, key, compatible_keys=()):
        if hasattr(self, "key"):
            assert self.key in compatible_keys
            key = self.key
        return super().open(key)


@pytest.mark.parametrize(
    "digest",
    [
        LF,
        CRLF,
        "f78c92a24e955f939150de59668c7d3039786f5aa6341ccf882c1491cc3d7de1",
        "1ea1f84eea8c5cddd09d30443bd149b782dadd3ba9e416458e1cfda07f42ee69",
        "4954ae8ecc71e5113d750fb35cf4d6b66e730df53e1d5600dfec484ffe441671",
        "fa214f5acd6372e43dfa187f1a321ce8c0e1c0faa6ab9c4423561d18be8f7000",
        "c2d673ec1ced9f4ba363f8dc88d8b1e9ab41ddefd477ec63e2e318f612997a82",
        "72f53e7bf3c0479f800d2aacf3f0951bf546ea5666364591183d0593edd58754",
        "ec7215a9510f0aaf4b35ef2dce43ca2a6eb8e69841110435d7023ae4844e23da",
        "6bf585812682329ddb112c4da4c1aae27f2bb6b9ab3b18abcf7403dd299d99bc",
        "b51641360be3c79f8f9b39a1c325f2bafaf763f682789cf35e347b8147d3a6b6",
        "319fd5f7565176375ce992deb867bc761dc62228207426b545484b6a2ebf9c2f",
        "c27acec3d6b5604e269db146c4d99ad68d942e32677655b6ae9c101a62e39a78",
        "2bc028e7d5611cdea7958a7cee4b7e802a90a3334560459d104309f39a3f6d7f",
    ],
)
@pytest.mark.parametrize("completed", [True, False])
def test_only_primary_is_compatible(tmp_path, monkeypatch, digest, completed):
    db = Previous(config(tmp_path / "db", 1))
    calls = []

    def process(replies):
        return run(
            tmp_path,
            PAIR,
            replies,
            version="4.2",
            store=db,
            calls=calls,
            max_calls=2 if completed else 1,
        )

    with monkeypatch.context() as patch:
        patch.setattr(compatibility, "runtime_implementation_digest", lambda: digest)
        answers = [{"uncertain": ["F1"]}, {"confirmed": ["F1"]}]
        if completed:
            assert process(answers).facts
        else:
            with pytest.raises(ContinueSemantic):
                process(answers)
    calls.clear()
    assert not process([{"rejected": ["F1"]}]).facts
    assert len(calls) == 1
    assert "Независимо" in calls[0][1][0]["content"]
    assert not process([]).facts
    assert len(calls) == 1


def test_revalidate_old_discovery(tmp_path, monkeypatch):
    from genealogy_extraction import semantic_evidence42

    db = Previous(config(tmp_path / "db", 1))
    source = LINK + " Есть дополнение. Документ подтверждает отсутствие отцовства."
    with monkeypatch.context() as patch:
        patch.setattr(compatibility, "runtime_implementation_digest", lambda: LF)
        patch.setattr(semantic_evidence42, "contradicted", lambda *_: False)
        with pytest.raises(ContinueSemantic):
            run(
                tmp_path,
                source,
                [{"additional_facts": [["parent", "P01", "P02", None, LINK]]}],
                version="4.2",
                store=db,
                max_calls=1,
            )
    result = run(tmp_path, source, [], version="4.2", store=db, max_calls=1)
    assert not result.facts
    assert result.diagnostics.semantic_stages["semantic_42"]["migration_veto"] == 1


def test_changed_primary_packet_fails_closed(tmp_path, monkeypatch):
    db = Previous(config(tmp_path / "db", 1))
    with monkeypatch.context() as patch:
        patch.setattr(compatibility, "runtime_implementation_digest", lambda: LF)
        with pytest.raises(ContinueSemantic):
            run(tmp_path, PAIR, [{"uncertain": ["F1"]}], version="4.2", store=db, max_calls=1)

    def corrupt(state):
        next(v for k, v in state["rows"].items() if k.endswith("/p0"))["packet"] = "wrong"

    db.update(db.key, corrupt)
    with pytest.raises(ValueError, match="changed during replay"):
        run(tmp_path, PAIR, [], version="4.2", store=db, max_calls=1)


def test_old_tab_joined_packet_restarts_only_affected_primary(tmp_path, monkeypatch):
    from test_semantic_discovery42 import check
    from test_semantic_discovery42 import run as discover

    db = Previous(config(tmp_path / "db", 1))
    source = "Сын\tОтец\nПавел\tИлья"
    with monkeypatch.context() as patch:
        patch.setattr(compatibility, "runtime_implementation_digest", lambda: LF)
        assert discover(tmp_path, source, store=db)[0].facts

    # Simulate the old tab-joined mention fingerprint; the saved response and
    # any old review remain untrusted. Non-TSV corruption still fails closed.
    def old_packet(state):
        next(v for k, v in state["rows"].items() if k.endswith("/p0"))["packet"] = "old-tab-joined"

    db.update(db.key, old_packet)
    result, calls = discover(tmp_path, source, store=db)
    check(result, [("parent", "Павел", "Илья")])
    assert len(calls) == 2  # one fresh primary + one independent review
    result, calls = discover(tmp_path, source, store=db)
    check(result, [("parent", "Павел", "Илья")])
    assert not calls
