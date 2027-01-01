"""Offline Git snapshots and reserved, local llama.cpp servers only. See Resume.md."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from functools import partial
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
    publish_bytes(path, data)


def publish_bytes(path, data):
    blob = hashlib.sha256(data).hexdigest()
    for dest, content in [
        (path, data),
        (path.with_suffix(".sha256"), (blob + "  " + path.name + "\n").encode()),
    ]:
        if dest.exists():
            require(dest.read_bytes() == content, "Artifact mismatch")
            continue
        if os.name == "nt":
            # Windows cannot fchmod or link a NamedTemporaryFile opened for
            # automatic deletion. Close it before publishing; rename on Windows
            # fails if the destination exists, so it remains write-once.
            # chmod sets the read-only attribute; the directory's ACL applies.
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                temporary = Path(tmp.name)
                try:
                    tmp.write(content)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                except BaseException:
                    tmp.close()
                    temporary.unlink()
                    raise
            try:
                temporary.chmod(0o400)
                os.rename(temporary, dest)
            finally:
                # On success the temporary name is gone. On failure it may
                # be read-only; only restore permissions on this private temp.
                if temporary.exists():
                    temporary.chmod(0o600)
                    temporary.unlink()
        else:
            with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
                tmp.write(content)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.fchmod(tmp.fileno(), 0o400)
                os.link(tmp.name, dest)


def verify(path):
    require(
        path.with_suffix(".sha256").read_text(encoding="utf-8")
        == digest(path) + "  " + path.name + "\n",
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
    if not inventory or not devices:
        raise ProbeUnavailable("GPU inventory unavailable")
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
        require(proc.exists(), "Reserved PID disappeared")
        sockets = set()
        for fd in (proc / "fd").iterdir():
            try:
                sockets.add(os.readlink(fd))
            except FileNotFoundError:
                continue
        process_start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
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
            [
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
                process_start,
                digest(proc / "exe"),
            ]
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
            slots = client.get(p.url + "/slots").raise_for_status().json()
            require(isinstance(slots, list) and len(slots) == 1, "Single slot required")
            require(type(slots[0].get("is_processing")) is bool, "Unknown slot state")
            if slots[0]["is_processing"]:
                raise RuntimeError("Busy")
            defaults.append(
                client.get(p.url + "/props")
                .raise_for_status()
                .json()["default_generation_settings"]
            )
        require(defaults[0] == defaults[1], "Different server parameters")
    return defaults[0]


class Trace(httpx.BaseTransport):
    """Capture response bytes before JSON decoding, including interrupted bodies."""

    def __init__(self, stage, transport, cycle):
        self.stage = stage
        self.transport = transport
        self.cycle = cycle

    def handle_request(self, request):
        if request.url.path != "/v1/chat/completions":
            return self.transport.handle_request(request)
        payload = json.loads(request.content)
        attempt = uuid4().hex
        started = time.monotonic()
        event = dict(
            start=time.time(),
            attempt_id=attempt,
            cycle=self.cycle,
            endpoint=str(request.url.copy_with(query=None, username="", password="")),
            request_sha=hashlib.sha256(request.content).hexdigest(),
            parameters={
                k: payload[k]
                for k in (
                    "temperature",
                    "model",
                    "top_p",
                    "top_k",
                    "min_p",
                    "seed",
                    "max_tokens",
                    "max_completion_tokens",
                    "stream",
                    "frequency_penalty",
                    "presence_penalty",
                    "repeat_penalty",
                    "stop",
                    "chat_template_kwargs",
                )
                if k in payload
            },
            response_format=payload.get("response_format", {}).get("type"),
            timeout=request.extensions.get("timeout"),
        )
        publish(self.stage / f"sent-{attempt}.json", event)
        body = bytearray()
        event.update(complete_read=False, error=None, status=None)
        try:
            response = self.transport.handle_request(request)
            event.update(
                status=response.status_code,
                headers_end=time.time(),
                encoding=response.headers.get("content-encoding", "identity"),
            )
            try:
                parts = (response.content,) if response.is_stream_consumed else response.iter_raw()
                for part in parts:
                    body.extend(part)
                    if len(body) > 4 * 1024 * 1024:
                        raise httpx.ReadError("Response exceeds capture limit", request=request)
                event["complete_read"] = True
            finally:
                response.close()
            if response.is_error:
                event["error"] = f"HTTP_{response.status_code}"
            # Replay the same encoded entity through the ordinary httpx decoder.
            replay = httpx.Response(
                response.status_code,
                headers=response.headers,
                stream=httpx.ByteStream(bytes(body)),
                request=request,
            )
            if event["encoding"] == "identity":
                try:
                    obj = json.loads(body)
                except (ValueError, RecursionError):
                    obj = None
                if isinstance(obj, dict):
                    usage = obj.get("usage")
                    if isinstance(usage, dict):
                        event["usage"] = {
                            k: usage[k]
                            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                            if type(usage.get(k)) is int
                        }
                    event["model_matches"] = (
                        obj.get("model") == payload.get("model") if "model" in obj else None
                    )
            return replay
        except Exception as exc:
            event["error"] = type(exc).__name__
            raise
        finally:
            raw = self.stage / f"response-{attempt}.bin"
            publish_bytes(raw, bytes(body))
            publish(
                self.stage / f"attempt-{attempt}.json",
                dict(
                    event,
                    end=time.time(),
                    seconds=time.monotonic() - started,
                    response=raw.name,
                    bytes=len(body),
                    sha256=digest(raw),
                ),
            )


def attempt_summary(stage, urls):
    totals = {
        url: dict(
            attempts=0,
            complete_reads=0,
            errors=0,
            unfinished=0,
            seconds=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            usage_reports=0,
        )
        for url in urls
    }
    first = None
    last = None
    for path in sorted(stage.glob("sent-*.json")):
        sent = json.loads(path.read_bytes())
        first = min(first or sent["start"], sent["start"])
        node = totals[sent["endpoint"].removesuffix("/v1/chat/completions")]
        node["attempts"] += 1
        end = stage / f"attempt-{sent['attempt_id']}.json"
        if not end.exists():
            node["unfinished"] += 1
            continue
        row = json.loads(end.read_bytes())
        last = max(last or row["end"], row["end"])
        node["seconds"] += row["seconds"]
        node["errors"] += int(bool(row["error"]))
        node["complete_reads"] += int(row["complete_read"])
        node["usage_reports"] += int(bool(row.get("usage")))
        for key in ("prompt_tokens", "completion_tokens"):
            node[key] += row.get("usage", {}).get(key, 0)
    return dict(
        nodes=totals,
        first=first,
        last=last,
        attempt_seconds=sum(n["seconds"] for n in totals.values()),
        wall_seconds=last - first if last is not None else None,
    )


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

    last = None
    stalled = 0

    def next_cycle(state):
        cycle = state.get("cycle", 0) + 1
        require(cycle <= pool.max_cycles, "Cycle limit")
        state["cycle"] = cycle
        return cycle

    for _ in range(pool.max_cycles):
        ledger.cycle = ledger.update("comparison-cycle", next_cycle)
        publish(stage / f"start-{ledger.cycle}.json", dict(cycle=ledger.cycle, start=time.time()))
        require(ledger.seconds_left() > 0, "Deadline")
        worker = SemanticExtractor(
            QwenClient(settings, transport=Trace(stage, transport, ledger.cycle))
        )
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
        usage = attempt_summary(stage, [p.url for p in pool.endpoints])
        cycles = ledger.update(ledger.key, lambda state: state.get("cycles", {}))
        return dict(
            endpoint_attempts={url: m["attempts"] for url, m in usage["nodes"].items()},
            attempt_metrics=usage,
            cycle_metrics=cycles,
            version=version,
            review_max_calls=settings.review_max_calls,
            complete=complete,
            raw=result.model_dump(mode="json"),
            report=ledger.report(),
            pool=pool.model_dump(mode="json"),
            cycles=ledger.cycle,
        )
    raise TimeoutError("Cycle limit")


def safe_failure(exc):
    """No exception strings, source code, absolute paths, locals or stderr text.

    Pydantic validation errors can include the entire input; a structured
    stack contains useful locations without serializing those values.
    """

    def identifier(value):
        return value if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.<>-]{0,95}", value) else "redacted"

    return dict(
        error=identifier(type(exc).__name__),
        traceback=[
            dict(
                file=identifier(Path(frame.filename).name),
                function=identifier(frame.name),
                line=frame.lineno,
            )
            for frame in traceback.extract_tb(exc.__traceback__, limit=-16)
        ],
    )


def child():
    folder, stage, source, version, sha = sys.argv[2:]
    root = Path(folder) / SERVICE
    sys.path[:0] = [str(root / p) for p in ("extraction/src", "recognition/src", "extraction")]
    stage = Path(stage)
    config = json.loads((stage.parents[1] / "manifest.json").read_bytes())["config"]
    started = time.time()
    try:
        value = run_stage(stage, version, Path(source), config)
        first = min(json.loads(p.read_bytes())["start"] for p in stage.glob("start-*.json"))
        value.update(first_start=first, elapsed_all_runs=time.time() - first)
    except Exception as exc:
        publish(
            stage / f"failure-{uuid4().hex}.json",
            dict(start=started, end=time.time(), sha=sha, complete=False, **safe_failure(exc)),
        )
        return 1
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
    return 0


class ProbeUnavailable(Exception):
    """Only a read-only check may be retried by the comparison driver."""


def probe(config, expected=None, log=None):
    for i, delay in enumerate((0, 1, 2, 4)):
        if delay:
            time.sleep(delay)
        try:
            hardware_id = hardware(config)
            if expected is not None:
                require(hardware_id == expected[0], "Changed GPU process or model file")
            defaults = preflight(config)
            if expected is not None:
                require(defaults == expected[1], "Changed server settings")
            return hardware_id, defaults
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in {408, 429, 500, 502, 503, 504}:
                raise
            reason = f"HTTP_{exc.response.status_code}"
        except RuntimeError as exc:
            if str(exc) != "Busy":
                raise
            reason = "Busy"
        except (
            httpx.TransportError,
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
            json.JSONDecodeError,
            ProbeUnavailable,
        ) as exc:
            reason = type(exc).__name__
        if log is not None:
            publish(
                log / f"probe-{uuid4().hex}.json",
                dict(time=time.time(), number=i + 1, error=reason),
            )
    raise ProbeUnavailable("Read-only checks exhausted")


def order_for(index, pins):
    # Balanced Latin square. Every ordered pair occurs once per four documents.
    labels = list(pins)
    return [labels[(index + j) % 4] for j in (0, 1, 3, 2)]


def validate_trace(stage):
    """Validate all response and sent records, including failed attempts."""
    # Do not silently accept raw response orphans, or a corrupted sent record
    # without an attempt record. An interrupted transmission may have a sent
    # record without a response; its unfinished status remains observable.
    for path in stage.glob("sent-*.json"):
        verify(path)
        row = json.loads(path.read_bytes())
        require(row["attempt_id"] == path.stem.removeprefix("sent-"), "Wrong sent identity")
    for path in stage.glob("response-*.bin"):
        verify(path)
        attempt = path.stem.removeprefix("response-")
        require((stage / f"sent-{attempt}.json").exists(), "Orphan raw response")
    for path in stage.glob("attempt-*.json"):
        verify(path)
        event = json.loads(path.read_bytes())
        attempt = path.stem.removeprefix("attempt-")
        raw = stage / f"response-{attempt}.bin"
        sent = stage / f"sent-{attempt}.json"
        verify(sent)
        verify(raw)
        meta = json.loads(sent.read_bytes())
        require(
            event["attempt_id"] == attempt
            and all(event[k] == v for k, v in meta.items())
            and event["response"] == raw.name
            and digest(raw) == event["sha256"]
            and raw.stat().st_size == event["bytes"]
            and event.get("model_matches") is not False,
            "Response or served model mismatch",
        )


def validate_result(stage, sha, version, config):
    result = stage / "result.json"
    verify(result)
    row = json.loads(result.read_bytes())
    require(
        row["sha"] == sha
        and row["document"] == stage.name
        and row["version"] == version
        and row["model_sha"] == config["model_sha256"]
        and hashlib.sha256(row["raw"]["request"]["text"].encode()).hexdigest() == stage.name,
        "Wrong result identity",
    )
    urls = [n["profile"]["url"] for n in config["nodes"]]
    require([p["url"] for p in row["pool"]["endpoints"]] == urls, "Changed endpoints")
    validate_trace(stage)
    require(attempt_summary(stage, urls) == row["attempt_metrics"], "Changed attempts")
    return dict(sha256=digest(result), complete=row["complete"])


def process_stage(stage, sha, version, config, expected, launch):
    stage.mkdir(parents=True, exist_ok=True)
    require(
        stage.resolve() == stage and not (stage / "resume.db").is_symlink(), "Unsafe output path"
    )
    result = stage / "result.json"
    verified = stage / "verified.json"
    pending = stage / "pending-verification.json"
    intent = stage / "launch-intent.json"
    exited = stage / "child-exit.json"
    failed = stage / "failed.json"

    def failure(state, exc=None, **extra):
        # Terminal records are immutable. Never rerun or resume a failed
        # child's ledger: its physical generations may be uncertain.
        publish(
            failed,
            dict(
                state=state,
                time=time.time(),
                complete=False,
                **(safe_failure(exc) if exc else {}),
                **extra,
            ),
        )
        return False

    def checked_probe():
        # A changed reservation is global, not a document-specific error.
        try:
            probe(config, expected, stage)
        except ProbeUnavailable:
            raise
        except Exception as exc:
            if not failed.exists():
                failure("failed_verification", exc)
            raise

    try:
        require(
            all(p.is_file() and not p.is_symlink() for p in stage.iterdir()),
            "Unsafe stage artifacts",
        )
        for artifact in stage.glob("*.json"):
            verify(artifact)
        validate_trace(stage)
        if intent.exists():
            identity = json.loads(intent.read_bytes())
            require(
                all(
                    identity[k] == v
                    for k, v in dict(sha=sha, document=stage.name, version=version).items()
                ),
                "Launch identity mismatch",
            )
        if failed.exists():
            return False
        if verified.exists():
            require(
                exited.exists() and json.loads(exited.read_bytes())["returncode"] == 0,
                "Missing successful child receipt",
            )
            require(
                json.loads(verified.read_bytes()) == validate_result(stage, sha, version, config),
                "Invalid verification record",
            )
            return True
        if intent.exists() and not exited.exists():
            return failure("interrupted_child")
        if not intent.exists():
            # No previous child artifacts may be imported into a new launch.
            require(
                not result.exists()
                and not pending.exists()
                and not exited.exists()
                and not (stage / "resume.db").exists(),
                "Unverified previous child artifacts",
            )
            checked_probe()
            publish(intent, dict(sha=sha, document=stage.name, version=version, time=time.time()))
            try:
                launch()
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
                publish(
                    exited,
                    dict(
                        time=time.time(),
                        returncode=getattr(exc, "returncode", None),
                        **safe_failure(exc),
                    ),
                )
                return failure("child_failed", exc, returncode=getattr(exc, "returncode", None))
            publish(exited, dict(time=time.time(), returncode=0))
        receipt = json.loads(exited.read_bytes())
        if receipt["returncode"] != 0:
            return failure("child_failed", returncode=receipt["returncode"])
        record = validate_result(stage, sha, version, config)
        publish(pending, dict(record, state="pending_verification", sha=sha, document=stage.name))
        checked_probe()
        require(
            validate_result(stage, sha, version, config) == record,
            "Result changed during verification",
        )
        publish(verified, record)
        return True
    except ProbeUnavailable:
        print(
            stage.parent.name,
            stage.name,
            "pending verification" if result.exists() else "waiting for preflight",
            flush=True,
        )
        return False
    except Exception as exc:
        # Integrity errors must not be scored; preserve the precise safe
        # error and fail closed instead of silently retrying corrupted output.
        if not failed.exists():
            failure("failed_verification", exc)
        raise


def launch_child(folder, stage, path, version, sha, lock):
    print(stage.parent.name, stage.name, flush=True)
    subprocess.run(
        [
            sys.executable,
            "-IB",
            str(HERE),
            "--child",
            str(folder),
            str(stage),
            str(path),
            version,
            sha,
        ],
        check=True,
        timeout=3600,
        pass_fds=(lock.fileno(),),
        cwd=folder,
        env={"PATH": os.defpath, "HOME": str(folder)},
        # The child emits only a structured, bounded safe stack on failure.
        # Never collect arbitrary interpreter stderr/stdout containing inputs.
        stderr=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )


def compare_all(out, pins, inputs, config, expected, lock, candidate_version="4.3"):
    with tempfile.TemporaryDirectory() as tmp:
        folders = {label: Path(tmp) / label for label in pins}
        for label, sha in pins.items():
            snapshot(sha, folders[label])
        todo = [(label, key) for i, key in enumerate(inputs) for label in order_for(i, pins)]
        for _ in range(2):
            deferred = []
            for label, key in todo:
                stage = out / label / key
                version = candidate_version if label == "candidate" else label
                launch = partial(
                    launch_child, folders[label], stage, inputs[key], version, pins[label], lock
                )
                if not process_stage(stage, pins[label], version, config, expected, launch):
                    if not (stage / "failed.json").exists():
                        deferred.append((label, key))
            if not deferred:
                return
            todo = deferred
        print(f"{len(todo)} stages pending. Resume with identical inputs", flush=True)


def main():
    import fcntl

    parser = argparse.ArgumentParser()
    for name in ("documents", "reservation", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--candidate-version", choices=("4.2", "4.3"), default="4.3")
    args = parser.parse_args()
    require(sys.flags.isolated and sys.flags.dont_write_bytecode, "Use python -IB")
    os.umask(0o077)
    head = git("rev-parse", "HEAD")
    require(head == args.candidate and head != BASE, "Wrong candidate SHA")
    git("merge-base", "--is-ancestor", BASE, head)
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
        config = {k: config[k] for k in ("nodes", "dedicated", "ocr_gpu", "model_sha256")}
        config["nodes"] = [
            {k: node[k] for k in ("pid", "gpu", "gguf", "profile")} for node in config["nodes"]
        ]
        for node in config["nodes"]:
            url = node["profile"]["url"]
            if url.startswith("http://localhost:"):
                node["profile"]["url"] = url.replace("localhost", "127.0.0.1", 1)
        sys.path[:0] = [str(HERE.parent / p) for p in ("src", "../recognition/src", ".")]
        fingerprints, defaults = probe(config)
        for file in {Path(n["gguf"]) for n in config["nodes"]}:
            require(digest(file) == config["model_sha256"], "Wrong model revision")
        out.mkdir(exist_ok=True)
        require(
            out.stat().st_uid == os.getuid() and out.stat().st_mode & 0o077 == 0,
            "Private output required",
        )
        manifest = out / "manifest.json"
        require(manifest.exists() or not any(out.iterdir()), "Unknown output")
        if manifest.exists():
            verify(manifest)
            frozen = json.loads(manifest.read_bytes())
            require(
                frozen["hardware"] == fingerprints
                and frozen["defaults"] == defaults
                and frozen["config"] == config
                and frozen.get("candidate_version", "4.2") == args.candidate_version,
                "Changed model, GPU process or reservation",
            )
        publish(
            manifest,
            dict(
                config=config,
                hardware=fingerprints,
                defaults=defaults,
                pins=pins,
                candidate_version=args.candidate_version,
                order={key: order_for(i, pins) for i, key in enumerate(inputs)},
                schema="comparison-run-v2",
                runner_sha256=digest(HERE),
                common=dict(review_max_calls=8, deadline_seconds=320, process_timeout=3600),
                documents={k: p.name for k, p in inputs.items()},
                python=sys.version,
                dependencies={
                    k: package_version(k)
                    for k in ("httpx", "pydantic", "Pillow", "PyYAML", "pymorphy3")
                },
            ),
        )
        try:
            compare_all(
                out, pins, inputs, config, (fingerprints, defaults), lock, args.candidate_version
            )
        finally:
            rows = summarize(out, pins, inputs, config, args.candidate_version)
            pending_count = sum(r["state"] in {"not_started", "pending"} for r in rows)
            # Keep immutable historical summaries during resumable runs. A
            # terminal plan (even with failures) publishes summary.json.
            destination = (
                out / f"summary-{uuid4().hex}.json" if pending_count else out / "summary.json"
            )
            publish(destination, rows)
            print(
                f"Planned: {len(rows)}; verified: {sum(r['state'] == 'verified' for r in rows)}; "
                f"incomplete: {sum(not r['complete'] for r in rows)}",
                flush=True,
            )
        return 0 if all(r["complete"] for r in rows) else 2


def summarize(out, pins, inputs, config, candidate_version):
    rows = []
    for label, sha in pins.items():
        for key in inputs:
            stage = out / label / key
            row = dict(label=label, sha=sha, document=key, complete=False, state="not_started")
            version = candidate_version if label == "candidate" else label
            try:
                if (stage / "failed.json").exists():
                    verify(stage / "failed.json")
                    row.update(
                        state="failed", failure=json.loads((stage / "failed.json").read_bytes())
                    )
                elif (stage / "verified.json").exists():
                    receipt = stage / "child-exit.json"
                    verify(receipt)
                    require(json.loads(receipt.read_bytes())["returncode"] == 0, "Failed child")
                    verify(stage / "verified.json")
                    record = validate_result(stage, sha, version, config)
                    require(
                        json.loads((stage / "verified.json").read_bytes()) == record,
                        "Invalid verification record",
                    )
                    result = stage / "result.json"
                    value = json.loads(result.read_bytes())
                    row.update(
                        state="verified",
                        **record,
                        endpoint_attempts=value["endpoint_attempts"],
                        attempt_metrics=value["attempt_metrics"],
                        elapsed_all_runs=value["elapsed_all_runs"],
                        cycles=value["cycles"],
                    )
                elif stage.exists():
                    row["state"] = "pending"
                if stage.exists() and row["state"] != "verified":
                    row["child_failures"] = []
                    for failure in sorted(stage.glob("failure-*.json")):
                        verify(failure)
                        row["child_failures"].append(json.loads(failure.read_bytes()))
                    validate_trace(stage)
                    urls = [n["profile"]["url"] for n in config["nodes"]]
                    row["attempt_metrics"] = attempt_summary(stage, urls)
            except Exception as exc:
                row.update(state="failed_integrity", complete=False, failure=safe_failure(exc))
            rows.append(row)
    return rows


if __name__ == "__main__":
    try:
        sys.exit(child() if sys.argv[1:2] == ["--child"] else main())
    except Exception as exc:
        print(json.dumps(safe_failure(exc)), file=sys.stderr)
        sys.exit(1)
