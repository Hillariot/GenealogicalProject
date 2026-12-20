"""Fixed-output window comparison. Only --live-pool enables HTTP."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

from benchmark_recovery import quality, reverify, sweep_request
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import MAX_SOURCE_CHARS, SemanticExtractor
from genealogy_extraction.semantic_benchmark import evidence, write_report
from replay_semantic import reference


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def measure(result, gold):
    d = result.diagnostics
    endpoints = {k: v for k, v in d.semantic_stages.items() if k.startswith("endpoint_")}
    return dict(
        quality=quality(result, gold) if gold else None,
        evidence=evidence(result),
        coverage=d.semantic_covered_chars / len(result.request.text),
        identity=d.semantic_stages.get("document_identity"),
        calls=d.total_generation_calls or 0,
        prompt=d.total_prompt_tokens,
        completion=d.total_completion_tokens,
        scheduler=d.semantic_stages.get("scheduler"),
        endpoints=endpoints,
        retries=sum(m.get("retries", 0) for m in endpoints.values()),
        switches=sum(m.get("switches", 0) for m in endpoints.values()),
        errors=sum(m.get("errors", 0) + m.get("rejected", 0) for m in endpoints.values()),
        attempts=d.semantic_attempts,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--saved", type=Path, action="append", default=[])
    parser.add_argument("--live-pool", type=Path)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--allow-crlf",
        action="store_true",
        help="Require exact LF-normalized identity and hash for scoring, keep original offsets",
    )
    args = parser.parse_args()
    if args.runs < 1 or args.output.exists():
        parser.error("Use a positive run count and a new output file")
    request = ExtractionRequest.model_validate_json(args.request.read_bytes())
    text = request.text
    if not text or len(text) > MAX_SOURCE_CHARS:
        parser.error("Input must fit the unrestricted reference window")
    with ZipFile(args.archive) as source:
        expected = source.read("genealogy_large_test.txt").decode("utf-8-sig")
        data = json.loads(source.read("genealogy_large_gold.json"))
    scored = text.replace("\r\n", "\n") if args.allow_crlf else text
    if scored != expected or digest(scored) != data["text_sha256"]:
        parser.error("Reference text or SHA-256 mismatch")
    gold = reference(data)
    report = dict(
        mode="live" if args.live_pool else "offline",
        chars=len(text),
        text_sha256=digest(text),
        scoring_sha256=digest(scored),
        saved=[],
        runs=[],
    )
    with TemporaryDirectory() as tmp:
        mock = SemanticPool(
            database=Path(tmp) / "mock.db",
            checkpoint_ttl=0,
            endpoints=[
                dict(url=f"http://mock-{i}.invalid", max_tokens=8192, context_tokens=65536)
                for i in range(2)
            ],
        )
        for file in args.saved:
            raw = json.loads(file.read_bytes())
            saved = ExtractionResult.model_validate_json(json.dumps(raw.get("data", raw)))
            if saved.request.text != text or saved.text_sha256 != digest(text):
                parser.error("Artifact belongs to another document")
            record = dict(original=measure(saved, gold))
            if saved.diagnostics.semantic_covered_chars == len(text) and all(
                r.semantic_window for r in saved.reviews
            ):
                record["reverified"] = measure(reverify(saved, mock), gold)
            report["saved"].append(record)
        if args.live_pool:
            pool = SemanticPool.model_validate_json(args.live_pool.read_bytes())
            model = pool.endpoints[0]
            if any(
                p.model_dump(exclude={"url"}) != model.model_dump(exclude={"url"})
                for p in pool.endpoints
            ):
                parser.error("Use identical generation profiles")
            report.update(
                model=model.model,
                max_output=model.max_tokens,
                temperature=model.temperature,
                context=model.context_tokens,
                instances=len(pool.endpoints),
            )
            for trial in range(args.runs):
                for size in (2048, 4096, 6144, 8192, None):
                    # An explicit cap equal to the hard source limit avoids the
                    # legacy length-dependent output cap in the default planner.
                    cfg = pool.model_copy(
                        update=dict(window_max_chars=size or MAX_SOURCE_CHARS, checkpoint_ttl=0)
                    )
                    worker = SemanticExtractor(QwenClient(QwenSettings(semantic_pool=cfg)))
                    started = perf_counter()
                    result = worker.extract(request)
                    elapsed = perf_counter() - started
                    report["runs"].append(
                        dict(
                            trial=trial + 1,
                            window=size,
                            wall_seconds=elapsed,
                            **measure(result, gold),
                        )
                    )
                    write_report(args.output, report)
        else:
            report["empty_response_scheduler_only"] = sweep_request(request, mock, args.runs)
    write_report(args.output, report)


if __name__ == "__main__":
    main()
