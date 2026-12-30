"""Synthetic, CPU-only tests. Never sends an HTTP request."""

import json
import subprocess
import sys

import httpx
import pytest


@pytest.fixture
def compare(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import compare_semantic

    return compare_semantic


def test_export_is_write_once(tmp_path, compare):
    out = tmp_path / "raw.json"
    compare.publish(out, {"value": "Факт"})
    compare.verify(out)
    with pytest.raises(ValueError, match="Artifact mismatch"):
        compare.publish(out, {"value": "Changed"})
    assert json.loads(out.read_bytes()) == {"value": "Факт"}


def test_comparison_restarts_after_disconnect_and_preserves_facts(tmp_path, compare):
    from verify_semantic_v41 import simulator

    source = tmp_path / "source.txt"
    source.write_text("Савелий Никитич Рыков родился 3 мая 1895 года.", encoding="utf-8")
    stage = tmp_path / compare.digest(source)
    stage.mkdir()
    cfg = {
        "nodes": [
            {"profile": {"url": f"http://node-{i}.invalid", "timeout_seconds": 150}}
            for i in range(2)
        ]
    }
    mock = simulator()
    attempts = []

    def handle(req):
        if req.url.path == "/v1/chat/completions":
            attempts.append(req.extensions["timeout"]["read"])
            if len(attempts) == 1:
                raise httpx.ReadTimeout("lost")
        return mock.handle_request(req)

    result = compare.run_stage(stage, "4.2", source, cfg, httpx.MockTransport(handle))
    assert result["complete"] and len(result["raw"]["facts"]) == 1
    assert attempts == [150, 150]
    assert result["cycles"] == 2
    restored = compare.run_stage(stage, "4.2", source, cfg, httpx.MockTransport(handle))
    assert restored["raw"]["facts"] == result["raw"]["facts"]
    assert len(attempts) == 2
    for p in stage.glob("*.json"):
        compare.verify(p)


@pytest.mark.parametrize("version", ["4.0", "4.1", "4.2", "candidate"])
def test_archived_entry_point(tmp_path, version, compare):
    sha = compare.PINS.get(version, compare.git("rev-parse", "HEAD"))
    if subprocess.run(["git", "cat-file", "-e", sha], cwd=compare.HERE.parent).returncode:
        pytest.skip("Historical Git object unavailable")
    folder = tmp_path / "code"
    compare.snapshot(sha, folder)
    source = tmp_path / "source.txt"
    source.write_text(
        "Борис Денисович Котов назван отцом Марии Борисовны Котовой.", encoding="utf-8"
    )
    stage = tmp_path / version / compare.digest(source)
    stage.mkdir(parents=True)
    compare.publish(
        tmp_path / "manifest.json",
        {
            "config": {
                "model_sha256": "synthetic",
                "nodes": [{"profile": {"url": f"http://n{i}.invalid"}} for i in range(2)],
            }
        },
    )
    script = """
import sys
sys.path.insert(0,sys.argv[1])
import compare_semantic as c
original = c.run_stage
def offline(*args):
    from verify_semantic_v4 import transport
    return original(*args, wire=transport("synthetic",{}))
c.run_stage = offline
c.child()
"""
    subprocess.run(
        [
            sys.executable,
            "-IB",
            "-c",
            script,
            str(compare.HERE.parent),
            str(folder),
            str(stage),
            str(source),
            "4.2" if version == "candidate" else version,
            sha,
        ],
        check=True,
        timeout=30,
    )
    out = stage / "result.json"
    compare.verify(out)
    row = json.loads(out.read_bytes())
    assert row["sha"] == sha and row["raw"]["request"]["text"] == source.read_text()
    assert row["report"]["reserved_calls"] > 0
