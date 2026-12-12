"""Opt-in local Qwen A/B scenario; default plan performs no model requests.

Uses existing gold loading, quality metrics, QwenClient and HybridReuseSession.
Library response caching here does not replace managed Backend DB-cache verification.
"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

from genealogy_extraction.benchmark import evaluate, load_cases, peak_ram_bytes, reference_summary
from genealogy_extraction.benchmark_audit import telemetry_summary
from genealogy_extraction.hybrid import AdaptiveHybridExtractor, HybridReuseSettings
from genealogy_extraction.qwen import QwenClient, QwenSettings
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.review_runtime import ReviewBudget, ReviewCache


def matrix():
    return [
        {"mode": mode, "review_calls": review, "cache": cache, "memory": memory}
        for mode in ("standard", "hybrid")
        for review in (0, 8)
        for cache in ((False, True) if mode == "hybrid" else (False,))
        for memory in ((False, True) if mode == "hybrid" else (False,))
    ]


def test_endpoint(value):
    settings = QwenSettings(url=value)
    if not settings.url or urlsplit(settings.url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError(
            "Use a loopback endpoint/tunnel to a dedicated nonproduction model instance"
        )
    return settings.url


def output_path(value):
    relative = Path(value)
    root = Path.cwd().resolve()
    target = (root / relative).resolve()
    if relative.is_absolute() or target == root or not target.is_relative_to(root):
        raise ValueError("Output must be a relative directory within the working directory")
    return target


def atomic_json(path, value):
    import os
    import tempfile

    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute", action="store_true", help="Explicitly allow real loopback requests"
    )
    parser.add_argument("--gold", type=Path, default=Path(__file__).with_name("kozlovka-gold.json"))
    parser.add_argument("--source-docx", type=Path)
    parser.add_argument("--output", default=".verification/nlp-matrix-plan")
    parser.add_argument("--mode", choices=("standard", "hybrid"), default="standard")
    parser.add_argument("--review-calls", type=int, choices=range(101), default=8)
    parser.add_argument("--cache", action="store_true")
    parser.add_argument("--memory", action="store_true")
    parser.add_argument(
        "--model", required=True, help="Existing server alias; never changes weights"
    )
    parser.add_argument(
        "--model-revision", required=True, help="Existing immutable weight checksum"
    )
    parser.add_argument("--qwen-url")
    parser.add_argument("--context-tokens", type=int, default=4096)
    parser.add_argument("--max-tokens", type=int, default=1536)
    parser.add_argument(
        "--repeats", type=int, default=3, help="One cold pass followed by warm/control passes"
    )
    args = parser.parse_args()
    if args.repeats < 2:
        parser.error("Use at least two passes to compare cold and warm/control")
    if args.mode == "standard" and (args.cache or args.memory):
        parser.error("Backend reuse is available only in hybrid")
    if not args.model_revision.strip():
        parser.error("An immutable model revision is required")
    target = output_path(args.output)
    issues = []
    cases = list(load_cases(args.gold, source_docx=args.source_docx, source_issues=issues))
    requests = [r.model_copy(update={"page_number": i + 1}) for i, (r, _, _) in enumerate(cases)]
    # Gold excerpts are ordered corpus fragments, not real page geometry or page boundaries.
    cases = [
        (r, coverage, expected) for r, (_, coverage, expected) in zip(requests, cases, strict=True)
    ]
    metadata = {
        "executed": False,
        "matrix": matrix(),
        "gold_sha256": hashlib.sha256(args.gold.read_bytes()).hexdigest(),
        "reference": reference_summary(cases, issues),
        "source_docx_verified": args.source_docx is not None,
        "model": args.model,
        "model_revision": args.model_revision,
        "corpus_scope": "ordered gold excerpts; not a full-page OCR or managed Backend cache benchmark",
        "measurements": None,
    }
    if not args.execute:
        print(json.dumps(metadata, ensure_ascii=False, indent=2))
        return
    endpoint = test_endpoint(args.qwen_url)
    settings = QwenSettings(
        url=endpoint,
        model=args.model,
        context_tokens=args.context_tokens,
        max_tokens=args.max_tokens,
        review_max_calls=args.review_calls,
        review_cache_entries=0,
    )
    # A new directory guarantees a cold application cache without deleting existing data.
    target.mkdir(parents=True, exist_ok=False)
    metadata["settings"] = settings.model_dump(mode="json", exclude={"url"})
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        shell=False,
    ).stdout.strip()
    metadata["code_sha"] = revision
    atomic_json(target / "manifest.json", metadata)
    measurements = []
    for repeat in range(args.repeats):
        events = []
        client = QwenClient(settings, telemetry=events.append)
        client.review_cache = ReviewCache(0)
        if args.mode == "hybrid":
            extractor = AdaptiveHybridExtractor(
                client,
                reuse=HybridReuseSettings(
                    cache_enabled=args.cache,
                    memory_enabled=args.memory,
                    cache_root=target / "cache",
                    model_revision=args.model_revision,
                ),
            )
        else:
            extractor = QwenExtractor(client)
        extractor.review_cache = ReviewCache(0)
        extractor.review_budget = ReviewBudget(args.review_calls)
        started = perf_counter()
        if args.mode == "hybrid":
            results = extractor.extract_document(requests, user_id="nonproduction-benchmark")
        else:
            results = [extractor.extract(request) for request in requests]
        elapsed = perf_counter() - started
        sample = {
            "pass": repeat,
            "cache_state": "cold" if repeat == 0 else "warm" if args.cache else "uncached_control",
            "seconds": elapsed,
            "requests": telemetry_summary(events),
            "quality": evaluate(results, cases),
            "review_calls": sum(result.diagnostics.review_calls for result in results),
            "peak_process_ram_bytes": peak_ram_bytes(),
            "gpu_resources": None,
        }
        atomic_json(target / f"results-{repeat}.json", [r.model_dump(mode="json") for r in results])
        measurements.append(sample)
        # Partial progress remains distinguishable from a completed measurement run.
        atomic_json(target / "measurements.json", measurements)
    metadata.update(executed=True, measurements=measurements)
    atomic_json(target / "manifest.json", metadata)
    print(json.dumps(metadata, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
