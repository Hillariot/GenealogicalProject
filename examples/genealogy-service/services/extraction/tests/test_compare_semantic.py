"""Synthetic, CPU-only tests. Never sends an HTTP request."""

import json
import os
import stat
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


@pytest.mark.parametrize("filename", ["raw.json", "Семья.json"])
def test_export_is_write_once(tmp_path, compare, filename):
    out = tmp_path / filename
    compare.publish(out, {"value": "Факт"})
    compare.verify(out)
    with pytest.raises(ValueError, match="Artifact mismatch"):
        compare.publish(out, {"value": "Changed"})
    assert json.loads(out.read_bytes()) == {"value": "Факт"}
    # The published file and checksum must both be read-only, with no temp
    # left behind (including Windows, where an open temp cannot be renamed).
    for path in (out, out.with_suffix(".sha256")):
        assert not path.stat().st_mode & stat.S_IWUSR
    assert set(tmp_path.iterdir()) == {out, out.with_suffix(".sha256")}


def test_export_does_not_replace_competing_destination(tmp_path, compare, monkeypatch):
    out = tmp_path / "raw.json"
    method = "rename" if os.name == "nt" else "link"
    original = getattr(compare.os, method)

    def race(source, dest):
        if dest == out:
            out.write_bytes(b"competing")
        return original(source, dest)

    monkeypatch.setattr(compare.os, method, race)
    with pytest.raises(FileExistsError):
        compare.publish(out, {"value": "new"})
    assert out.read_bytes() == b"competing"
    assert list(tmp_path.iterdir()) == [out]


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
    assert restored["cycles"] == 3
    assert restored["attempt_metrics"] == result["attempt_metrics"]
    assert sum(n["errors"] for n in restored["attempt_metrics"]["nodes"].values()) == 1
    assert restored["attempt_metrics"]["attempt_seconds"] > 0
    assert set(result["cycle_metrics"]) <= set(restored["cycle_metrics"])
    full = next(
        json.loads(p.read_bytes())
        for p in stage.glob("attempt-*.json")
        if json.loads(p.read_bytes())["complete_read"]
    )
    assert json.loads((stage / full["response"]).read_bytes())["choices"]
    for p in stage.glob("*.json"):
        compare.verify(p)


@pytest.mark.parametrize("version", ["4.0", "4.1", "4.2", "candidate", "candidate43"])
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
    if args[1] != "4.3":
        return original(*args, wire=transport("synthetic",{}))
    import httpx, json
    raw = transport("synthetic", {})
    def respond(req):
        if req.url.path != "/v1/chat/completions":
            return raw.handle_request(req)
        body = json.loads(req.content)
        packet = json.loads(body["messages"][-1]["content"].removesuffix("\\n/no_think"))
        if "additional_facts" in body["response_format"]["schema"]["properties"]:
            refs = {v[0]: k for k, v in packet["persons"].items()}
            answer = dict(additional_facts=[dict(k="parent",a=refs["Борис Денисович Котов"],b=refs["Марии Борисовны Котовой"],v=None,q=packet["text"])])
        else:
            answer = dict(confirmed=list(packet["candidates"]))
        return httpx.Response(200,json=dict(model=body["model"],choices=[dict(finish_reason="stop",message=dict(role="assistant",content=json.dumps(answer,ensure_ascii=False)))]))
    return original(*args, wire=httpx.MockTransport(respond))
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
            {"candidate": "4.2", "candidate43": "4.3"}.get(version, version),
            sha,
        ],
        check=True,
        timeout=30,
    )
    out = stage / "result.json"
    compare.verify(out)
    row = json.loads(out.read_bytes())
    assert row["sha"] == sha and row["raw"]["request"]["text"] == source.read_text(encoding="utf-8")
    assert row["report"]["reserved_calls"] > 0
    if version == "candidate43":
        assert row["complete"] and row["version"] == "4.3"
        assert len(row["raw"]["facts"]) == 1


def test_read_timeout_captures_partial_body_without_headers(tmp_path, compare):
    class Cut(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"choices":['
            raise httpx.ReadTimeout("private exception text")

    trace = compare.Trace(
        tmp_path,
        httpx.MockTransport(
            lambda _: httpx.Response(200, stream=Cut(), headers={"Set-Cookie": "secret"})
        ),
        7,
    )
    with httpx.Client(transport=trace) as client, pytest.raises(httpx.ReadTimeout):
        client.post(
            "http://one.invalid/v1/chat/completions",
            json={"model": "mock", "messages": ["private input"]},
            headers={"Authorization": "secret"},
        )
    event = json.loads(next(tmp_path.glob("attempt-*.json")).read_bytes())
    raw = tmp_path / event["response"]
    compare.verify(raw)
    assert raw.read_bytes() == b'{"choices":[' and compare.digest(raw) == event["sha256"]
    assert event["cycle"] == 7 and event["error"] == "ReadTimeout" and not event["complete_read"]
    for item in tmp_path.glob("*.json"):
        assert b"secret" not in item.read_bytes() and b"private" not in item.read_bytes()


def test_postflight_resumes_and_blocks_changed_hardware(tmp_path, compare, monkeypatch):
    from verify_semantic_v41 import simulator

    source = tmp_path / "doc.txt"
    source.write_text("Елизавета Кирилловна Зорина родилась 8 марта 1890 года.", encoding="utf-8")
    config = {
        "model_sha256": "synthetic",
        "nodes": [{"profile": {"url": f"http://host{i}.invalid"}} for i in range(2)],
    }
    monkeypatch.setattr(compare.time, "sleep", lambda _: None)
    monkeypatch.setattr(compare, "hardware", lambda _: "same")
    calls = []

    def defaults(_):
        calls.append("probe")
        if 1 < len(calls) <= 5:
            raise httpx.ReadTimeout("temporary")
        return "settings"

    monkeypatch.setattr(compare, "preflight", defaults)
    stage = tmp_path / "v" / compare.digest(source)
    launches = []

    def run():
        launches.append(1)
        row = compare.run_stage(stage, "4.2", source, config, simulator())
        compare.publish(
            stage / "result.json",
            dict(row, sha="commit", document=stage.name, model_sha="synthetic"),
        )

    def step():
        return compare.process_stage(stage, "commit", "4.2", config, ("same", "settings"), run)

    assert not step() and (stage / "pending-verification.json").exists()
    before = compare.digest(stage / "result.json")
    assert step() and step() and launches == [1]
    assert compare.digest(stage / "result.json") == before and len(calls) == 6
    stage = tmp_path / "other" / compare.digest(source)
    stage.mkdir(parents=True)
    compare.publish(
        stage / "launch-intent.json", dict(sha="commit", document=stage.name, version="4.2")
    )
    run()
    compare.publish(stage / "child-exit.json", dict(returncode=0))
    monkeypatch.setattr(compare, "hardware", lambda _: "different")
    with pytest.raises(ValueError, match="Changed GPU"):
        step()
    assert (stage / "failed.json").exists() and not (stage / "verified.json").exists()


def test_transient_probes_and_balanced_order(compare, monkeypatch):
    attempts = []

    def device(_):
        attempts.append(1)
        if len(attempts) == 1:
            raise subprocess.CalledProcessError(1, ["nvidia-smi"])
        if len(attempts) == 2:
            raise httpx.HTTPStatusError(
                "503",
                request=httpx.Request("GET", "http://test.invalid/props"),
                response=httpx.Response(503),
            )
        return [1, 2]

    monkeypatch.setattr(compare, "hardware", device)
    monkeypatch.setattr(compare, "preflight", lambda _: "defaults")
    monkeypatch.setattr(compare.time, "sleep", lambda _: None)
    assert compare.probe({}) == ([1, 2], "defaults") and len(attempts) == 3
    pins = dict(compare.PINS, candidate="sha")
    orders = [compare.order_for(i, pins) for i in range(4)]
    assert all(set(col) == set(pins) for col in zip(*orders, strict=True))
    assert len({(row[j], row[j + 1]) for row in orders for j in range(3)}) == 12


def test_plan_continues_after_child_failure_and_never_reuses_failed_ledger(
    tmp_path, compare, monkeypatch
):
    from verify_semantic_v41 import simulator

    inputs = {}
    for i, name in enumerate(("Александр", "Пётр", "Андрей", "Семён", "Иван")):
        path = tmp_path / f"synthetic{i}.txt"
        path.write_text(f"{name} Никитич Рыков родился 3 мая 1895 года.", encoding="utf-8")
        inputs[compare.digest(path)] = path
    config = {
        "model_sha256": "synthetic",
        "nodes": [{"profile": {"url": f"http://node-{i}.invalid"}} for i in range(2)],
    }
    out = tmp_path / "out"
    monkeypatch.setattr(compare, "snapshot", lambda *_: None)
    monkeypatch.setattr(compare, "probe", lambda *_: ("same", "settings"))
    launches = []
    pins = dict(compare.PINS, candidate="test-candidate")
    failed_key = list(inputs)[2]

    def launch(folder, stage, source, version, sha, lock):
        launches.append((stage.parent.name, stage.name))
        row = compare.run_stage(stage, "4.2", source, config, simulator())
        if stage.parent.name == "4.2" and stage.name == failed_key:
            # Model traffic already happened, but the child raises after it.
            try:
                raise ValueError("private synthetic input and token=secret")
            except ValueError as exc:
                compare.publish(stage / "failure-test.json", compare.safe_failure(exc))
            raise subprocess.CalledProcessError(1, ["private source path"])
        compare.publish(
            stage / "result.json",
            dict(
                row,
                version=version,
                sha=sha,
                document=stage.name,
                model_sha="synthetic",
                elapsed_all_runs=1,
            ),
        )

    monkeypatch.setattr(compare, "launch_child", launch)
    compare.compare_all(out, pins, inputs, config, ("same", "settings"), None)
    rows = compare.summarize(out, pins, inputs, config, "4.3")
    assert len(launches) == len(rows) == 20
    assert sum(r["state"] == "verified" for r in rows) == 19
    assert sum(not r["complete"] for r in rows) == 1
    failure = next(r for r in rows if r["state"] == "failed")
    assert failure["failure"]["returncode"] == 1
    assert failure["child_failures"][0]["error"] == "ValueError"
    assert sum(n["attempts"] for n in failure["attempt_metrics"]["nodes"].values()) > 0
    assert "private" not in json.dumps(failure) and "secret" not in json.dumps(failure)
    compare.compare_all(out, pins, inputs, config, ("same", "settings"), None)
    assert len(launches) == 20
    assert rows == compare.summarize(out, pins, inputs, config, "4.3")


def test_interrupted_child_is_not_replayed(tmp_path, compare):
    stage = tmp_path / "v" / "doc"
    stage.mkdir(parents=True)
    compare.publish(
        stage / "launch-intent.json", dict(sha="commit", document=stage.name, version="4.2")
    )
    (stage / "resume.db").write_bytes(b"partial")

    def launch():
        pytest.fail("Interrupted child must not start again")

    assert not compare.process_stage(stage, "commit", "4.2", {}, None, launch)
    assert json.loads((stage / "failed.json").read_bytes())["state"] == "interrupted_child"


def test_resume_rejects_unverified_artifacts(tmp_path, compare):
    stage = tmp_path / "v" / "doc"
    stage.mkdir(parents=True)
    (stage / "resume.db").write_bytes(b"old")
    with pytest.raises(ValueError, match="Unverified previous child artifacts"):
        compare.process_stage(
            stage, "commit", "4.2", {}, None, lambda: pytest.fail("unsafe replay")
        )
    assert not (stage / "verified.json").exists()


def test_safe_child_error_contains_no_validation_payload(compare):
    from pydantic import BaseModel, ValidationError

    class TestModel(BaseModel):
        amount: int

    with pytest.raises(ValidationError) as exc:
        TestModel(amount="private secret value")
    diagnostic = compare.safe_failure(exc.value)
    assert diagnostic["error"] == "ValidationError"
    assert len(diagnostic["traceback"]) <= 16
    assert "private secret value" not in json.dumps(diagnostic)
    assert all(set(frame) == {"file", "function", "line"} for frame in diagnostic["traceback"])


def test_pending_preflight_and_verified_results_resume_exactly(tmp_path, compare, monkeypatch):
    from verify_semantic_v41 import simulator

    source = tmp_path / "synthetic.txt"
    source.write_text("Александр Ильич Котов родился 5 мая 1900 года.", encoding="utf-8")
    inputs = {compare.digest(source): source}
    pins = dict(compare.PINS, candidate="test-candidate")
    config = {
        "model_sha256": "synthetic",
        "nodes": [{"profile": {"url": f"http://node-{i}.invalid"}} for i in range(2)],
    }
    out = tmp_path / "out"
    monkeypatch.setattr(compare, "snapshot", lambda *_: None)
    launches = []
    blocked = True

    def probe(_config, _expected, stage):
        if blocked and stage.parent.name == "4.2":
            raise compare.ProbeUnavailable("transient")

    def launch(folder, stage, source, version, sha, lock):
        launches.append(stage.parent.name)
        row = compare.run_stage(stage, "4.2", source, config, simulator())
        compare.publish(
            stage / "result.json",
            dict(
                row,
                version=version,
                sha=sha,
                document=stage.name,
                model_sha="synthetic",
                elapsed_all_runs=1,
            ),
        )

    monkeypatch.setattr(compare, "probe", probe)
    monkeypatch.setattr(compare, "launch_child", launch)
    compare.compare_all(out, pins, inputs, config, None, None)
    first = compare.summarize(out, pins, inputs, config, "4.3")
    assert len(launches) == 3
    assert {r["state"] for r in first} == {"verified", "pending"}
    blocked = False
    compare.compare_all(out, pins, inputs, config, None, None)
    second = compare.summarize(out, pins, inputs, config, "4.3")
    assert len(launches) == 4 and all(r["state"] == "verified" for r in second)
    assert all(r in second for r in first if r["state"] == "verified")


def test_stage_launch_identity_is_frozen(tmp_path, compare):
    stage = tmp_path / "version" / "doc"
    stage.mkdir(parents=True)
    compare.publish(
        stage / "launch-intent.json", dict(sha="old", document=stage.name, version="4.2")
    )
    with pytest.raises(ValueError, match="Launch identity mismatch"):
        compare.process_stage(stage, "new", "4.2", {}, None, lambda: pytest.fail("stale launch"))
    assert not (stage / "verified.json").exists()


def test_timeout_records_terminal_failure_without_rerunning(tmp_path, compare, monkeypatch):
    stage = tmp_path / "version" / "doc"
    monkeypatch.setattr(compare, "probe", lambda *_: None)
    launches = []

    def launch():
        launches.append(True)
        raise subprocess.TimeoutExpired(["private data"], 1)

    for _ in range(2):
        assert not compare.process_stage(stage, "commit", "4.2", {}, None, launch)
    assert len(launches) == 1
    failure = json.loads((stage / "failed.json").read_bytes())
    assert failure["error"] == "TimeoutExpired"
    assert failure["returncode"] is None
    assert "private data" not in json.dumps(failure)
