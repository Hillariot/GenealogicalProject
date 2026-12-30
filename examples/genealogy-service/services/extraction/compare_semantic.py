"""Offline Git snapshots and reserved, local llama.cpp servers only. See Resume.md."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter
from importlib.metadata import version as package_version
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

HERE = Path(__file__).resolve()
SERVICE = Path("examples/genealogy-service/services")
BASE = "f144d485d8691b36c72410b0daef2d887c976175"
PINS = {
    "4.0": "ecad6859319335cc2b68c6b504c4341b2e146ee7",
    "4.1": "8832432f7329bb265d3648ac126831b448bcd548",
    "4.2": BASE,
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def publish(path, value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode() + b"\n"
    blob = hashlib.sha256(data).hexdigest()
    for dest, content in [
        (path, data),
        (path.with_suffix(".sha256"), (blob + "  " + path.name + "\n").encode()),
    ]:
        if dest.exists():
            require(dest.read_bytes() == content, "Artifact mismatch")
            continue
        with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.fchmod(tmp.fileno(), 0o400)
            os.link(tmp.name, dest)


def verify(path):
    require(
        path.with_suffix(".sha256").read_text() == digest(path) + "  " + path.name + "\n",
        "Invalid checksum",
    )


def git(*args):
    return (
        subprocess.check_output(["git", "-C", str(HERE.parents[4]), *args], timeout=60)
        .strip()
        .decode()
    )


def snapshot(sha, folder):
    with tempfile.TemporaryFile() as out:
        subprocess.run(
            [
                "git",
                "-C",
                str(HERE.parents[4]),
                "archive",
                sha,
                str(SERVICE / "extraction/src"),
                str(SERVICE / "recognition/src"),
                *(str(SERVICE / "extraction" / f"verify_semantic_{v}.py") for v in ("v337", "v4")),
            ],
            stdout=out,
            check=True,
            timeout=60,
        )
        out.seek(0)
        with tarfile.open(fileobj=out) as archive:
            archive.extractall(folder, filter="data")


def hardware(config):
    # Fail closed on proxies, multi-GPU servers or unverifiable model files.
    rows = (
        subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=pid,gpu_uuid", "--format=csv,noheader,nounits"],
            timeout=10,
        )
        .decode()
        .splitlines()
    )
    devices = [tuple(map(str.strip, row.split(","))) for row in rows]
    inventory = set(
        subprocess.check_output(
            ["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader,nounits"], timeout=10
        )
        .decode()
        .splitlines()
    )
    require(config["ocr_gpu"] in inventory, "Unknown OCR GPU")
    gpus = {config["ocr_gpu"]}
    fingerprints = []
    for node in config["nodes"]:
        pid = str(int(node["pid"]))
        gpu = node["gpu"]
        require(
            gpu in inventory
            and gpu not in gpus
            and [d for d in devices if pid in d or gpu in d] == [(pid, gpu)],
            "GPU reservation mismatch",
        )
        gpus.add(gpu)
        proc = Path("/proc") / pid
        url = urlsplit(node["profile"]["url"])
        require(
            node["profile"]["url"] == f"http://127.0.0.1:{url.port}",
            "Direct loopback only",
        )
        sockets = {os.readlink(fd) for fd in (proc / "fd").iterdir()}
        require(
            any(
                row[1] in (f"0100007F:{url.port:04X}", f"00000000:{url.port:04X}")
                and row[3] == "0A"
                and f"socket:[{row[9]}]" in sockets
                for row in map(str.split, Path("/proc/net/tcp").read_text().splitlines()[1:])
            ),
            "Port owner mismatch",
        )
        require(Path(node["gguf"]).is_absolute(), "Absolute GGUF path required")
        model = Path(node["gguf"]).resolve(strict=True)
        stat = model.stat()
        require(
            any(
                len(row) == 6
                and row[5] == str(model)
                and int(row[4]) == stat.st_ino
                and int(row[3].split(":")[0], 16) == os.major(stat.st_dev)
                and int(row[3].split(":")[1], 16) == os.minor(stat.st_dev)
                for row in (
                    line.split(None, 5) for line in (proc / "maps").read_text().splitlines()
                )
            ),
            "Model mapping mismatch",
        )
        fingerprints.append(
            [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, digest(proc / "exe")]
        )
    require(len(gpus) == 3 and fingerprints[0][-1] == fingerprints[1][-1], "Server builds differ")
    return fingerprints


def preflight(config):
    from genealogy_extraction.qwen import ModelProfile
    from verify_semantic_v42 import check_profile

    profiles = [ModelProfile(**n["profile"]) for n in config["nodes"]]
    require(
        len(profiles) == 2
        and profiles[0].url != profiles[1].url
        and profiles[0].model_dump(exclude={"url"}) == profiles[1].model_dump(exclude={"url"}),
        "Unequal profiles",
    )
    require(
        all(p.tokenizer != "local" and p.tokenizer_path is None for p in profiles),
        "Use server tokenizer",
    )
    check_profile(profiles)
    with httpx.Client(timeout=5, trust_env=False) as client:
        defaults = []
        for p in profiles:
            require(
                len(client.get(p.url + "/slots").raise_for_status().json()) == 1,
                "Single slot required",
            )
            defaults.append(
                client.get(p.url + "/props")
                .raise_for_status()
                .json()["default_generation_settings"]
            )
        require(defaults[0] == defaults[1], "Different server parameters")
    return defaults[0]


def run_stage(stage, version, source, config, wire=None):
    from verify_semantic_v4 import (
        ContinueSemantic,
        ExtractionRequest,
        PrivateLedger,
        QwenClient,
        QwenSettings,
        SemanticExtractor,
        SemanticPool,
    )

    text = source.read_bytes().decode("utf-8")
    sha = hashlib.sha256(text.encode()).hexdigest()
    require(sha == stage.name, "Input changed")
    pool = SemanticPool(
        endpoints=[n["profile"] for n in config["nodes"]],
        database=stage / "resume.db",
        deadline_seconds=320,
    )
    settings = QwenSettings(semantic_version=version, semantic_pool=pool, review_max_calls=8)
    req = ExtractionRequest(
        source_id="offline",
        document_id="doc-" + sha[:24],
        page_id="page",
        input_version_id=sha,
        document_type="other",
        text=text,
    )
    ledger = PrivateLedger(pool, time.monotonic() + 3500)
    transport = wire or httpx.HTTPTransport(trust_env=False, retries=0)

    class Trace(httpx.BaseTransport):
        def handle_request(self, request):
            if request.url.path != "/v1/chat/completions":
                return transport.handle_request(request)
            event = dict(
                start=time.time(),
                endpoint=str(request.url),
                cycle=ledger.cycle,
                request_sha=hashlib.sha256(request.content).hexdigest(),
            )
            attempt = uuid4().hex
            payload = json.loads(request.content)
            event["parameters"] = {
                k: payload[k]
                for k in (
                    "temperature",
                    "model",
                    "top_p",
                    "top_k",
                    "seed",
                    "max_tokens",
                    "max_completion_tokens",
                    "chat_template_kwargs",
                )
                if k in payload
            }
            publish(stage / f"sent-{attempt}.json", event)
            try:
                response = transport.handle_request(request)
                event["status"] = response.status_code
                return response
            except Exception as exc:
                event["error"] = type(exc).__name__
                raise
            finally:
                publish(stage / f"attempt-{attempt}.json", dict(event, headers_end=time.time()))

    last = None
    stalled = 0
    for _ in range(pool.max_cycles):
        ledger.cycle += 1
        require(ledger.seconds_left() > 0, "Deadline")
        worker = SemanticExtractor(QwenClient(settings, transport=Trace()))
        worker.semantic_store = ledger
        try:
            result = worker.extract(req)
        except ContinueSemantic:
            report = ledger.report()
            mark = (
                report["completed"],
                ledger.update(ledger.key, lambda r: len(r.get("rows", {}))),
            )
            stalled = stalled + 1 if mark == last else 0
            last = mark
            publish(
                stage / f"cycle-{uuid4().hex}.json",
                dict(report, time=time.time(), cycle=ledger.cycle),
            )
            require(stalled < pool.max_stalled_cycles, "No progress")
            continue
        complete = (
            bool(result.reviews)
            and all(r.status == "completed" for r in result.reviews)
            and result.diagnostics.semantic_covered_chars == len(text)
        )
        used = Counter(json.loads(p.read_bytes())["endpoint"] for p in stage.glob("sent-*.json"))
        return dict(
            endpoint_attempts={p.url: used[p.url + "/v1/chat/completions"] for p in pool.endpoints},
            version=version,
            review_max_calls=settings.review_max_calls,
            complete=complete,
            raw=result.model_dump(mode="json"),
            report=ledger.report(),
            pool=pool.model_dump(mode="json"),
            cycles=ledger.cycle,
        )
    raise TimeoutError("Cycle limit")


def child():
    folder, stage, source, version, sha = sys.argv[2:]
    root = Path(folder) / SERVICE
    sys.path[:0] = [str(root / p) for p in ("extraction/src", "recognition/src", "extraction")]
    stage = Path(stage)
    config = json.loads((stage.parents[1] / "manifest.json").read_bytes())["config"]
    started = time.time()
    try:
        value = run_stage(stage, version, Path(source), config)
    except Exception as exc:
        publish(
            stage / f"failure-{uuid4().hex}.json",
            dict(start=started, end=time.time(), sha=sha, error=type(exc).__name__, complete=False),
        )
        raise
    publish(
        stage / "result.json",
        dict(
            value,
            start=started,
            end=time.time(),
            sha=sha,
            document=stage.name,
            model_sha=config["model_sha256"],
        ),
    )


def main():
    import fcntl

    parser = argparse.ArgumentParser()
    for name in ("documents", "reservation", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args()
    require(sys.flags.isolated and sys.flags.dont_write_bytecode, "Use python -IB")
    os.umask(0o077)
    head = git("rev-parse", "HEAD")
    require(
        head == args.candidate and git("show", "-s", "--format=%P", head) == BASE,
        "Expected direct candidate commit",
    )
    require(not git("status", "--porcelain", "--untracked-files=normal"), "Use a clean checkout")
    pins = dict(PINS, candidate=head)
    for sha in pins.values():
        require(git("rev-parse", sha + "^{commit}") == sha, "Wrong revision")
    out = args.output.resolve()
    docs = args.documents.resolve()
    require(
        not out.is_relative_to(docs) and not out.is_relative_to(HERE.parents[4]),
        "Separate output required",
    )
    files = sorted(docs.iterdir())
    require(
        files and all(p.is_file() and not p.is_symlink() and p.suffix == ".txt" for p in files),
        "Only plain .txt documents",
    )
    inputs = {digest(p): p for p in files}
    require(len(inputs) == len(files), "Duplicate input")
    for source in files:
        require(source.read_bytes().decode("utf-8").strip(), "Empty document")
    with args.reservation.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = json.load(lock)
        require(len(config["nodes"]) == 2 and config["dedicated"] is True, "Reserve both servers")
        fingerprints = hardware(config)
        for file in {Path(n["gguf"]) for n in config["nodes"]}:
            require(digest(file) == config["model_sha256"], "Wrong model revision")
        sys.path[:0] = [str(HERE.parent / p) for p in ("src", "../recognition/src", ".")]
        defaults = preflight(config)
        out.mkdir(exist_ok=True)
        require(
            out.stat().st_uid == os.getuid() and out.stat().st_mode & 0o077 == 0,
            "Private output required",
        )
        manifest = out / "manifest.json"
        require(manifest.exists() or not any(out.iterdir()), "Unknown output")
        publish(
            manifest,
            dict(
                config=config,
                hardware=fingerprints,
                defaults=defaults,
                pins=pins,
                documents={k: p.name for k, p in inputs.items()},
                python=sys.version,
                dependencies={
                    k: package_version(k) for k in ("httpx", "pydantic", "Pillow", "PyYAML")
                },
            ),
        )
        for label, sha in pins.items():
            with tempfile.TemporaryDirectory() as folder:
                snapshot(sha, folder)
                for key, path in inputs.items():
                    stage = out / label / key
                    stage.mkdir(parents=True, exist_ok=True)
                    require(
                        stage.resolve() == stage and not (stage / "resume.db").is_symlink(),
                        "Unsafe output path",
                    )
                    result = stage / "result.json"
                    for artifact in stage.glob("*.json"):
                        verify(artifact)
                    verified = stage / "verified.json"
                    if verified.exists():
                        require(
                            result.exists()
                            and json.loads(verified.read_bytes())["sha256"] == digest(result),
                            "Missing or altered result",
                        )
                        continue
                    require(not result.exists(), "Unverified result, quarantine this run")
                    print(label, key, flush=True)
                    try:
                        require(
                            hardware(config) == fingerprints and preflight(config) == defaults,
                            "Changed servers",
                        )
                        subprocess.run(
                            [
                                sys.executable,
                                "-IB",
                                str(HERE),
                                "--child",
                                folder,
                                str(stage),
                                str(path),
                                "4.2" if label == "candidate" else label,
                                sha,
                            ],
                            check=True,
                            timeout=3600,
                            pass_fds=(lock.fileno(),),
                            cwd=folder,
                            env={"PATH": os.defpath, "HOME": folder},
                            stderr=subprocess.DEVNULL,
                        )
                        verify(result)
                        require(
                            hardware(config) == fingerprints and preflight(config) == defaults,
                            "Changed servers",
                        )
                        publish(
                            verified,
                            dict(
                                sha256=digest(result),
                                complete=json.loads(result.read_bytes())["complete"],
                            ),
                        )
                    except Exception as exc:
                        publish(
                            stage / f"error-{uuid4().hex}.json",
                            dict(error=type(exc).__name__, time=time.time()),
                        )
                        raise
        rows = []
        for label, sha in pins.items():
            for key in inputs:
                result = out / label / key / "result.json"
                verify(result)
                row = json.loads(result.read_bytes())
                require(row["sha"] == sha and row["document"] == key, "Wrong result identity")
                rows.append(
                    dict(
                        label=label,
                        sha=sha,
                        document=key,
                        sha256=digest(result),
                        complete=row["complete"],
                        endpoint_attempts=row["endpoint_attempts"],
                    )
                )
        publish(out / "summary.json", rows)
        print(f"Returned {len(rows)} results. Incomplete: {sum(not r['complete'] for r in rows)}")


if __name__ == "__main__":
    child() if sys.argv[1:2] == ["--child"] else main()
