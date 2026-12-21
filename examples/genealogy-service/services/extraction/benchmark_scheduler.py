"""Offline by default. Only --live-pool enables actual HTTP. No source text in reports."""

import argparse
import hashlib
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import httpx
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.qwen_extraction import PARTIAL_NOTICE
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_benchmark import (
    Rows,
    accepted,
    evidence,
    replay_transport,
    score,
    score_graph,
    write_report,
)

ROOT = Path(__file__).parent
NAME = "Олег Львович Яшин"
TEXT = f"{NAME} родился 1 июля 1900 года."


def cases(archive):
    data = json.loads((ROOT / "tests/fixtures/semantic-research.json").read_text(encoding="utf-8"))
    data["review"] = {
        "gold": dict(
            text=TEXT,
            people=[[NAME, "1900-07-01", None]],
            parents=[],
            marriages=[],
            surname_changes=[],
        )
    }
    if archive:
        from replay_semantic import reference

        with ZipFile(archive) as source:
            text = source.read("genealogy_large_test.txt").decode("utf-8-sig")
            gold = json.loads(source.read("genealogy_large_gold.json"))
        if hashlib.sha256(text.encode()).hexdigest() != gold["text_sha256"]:
            raise ValueError("Text and evaluation reference differ")
        data["large"] = {"gold": dict(text=text, **reference(gold))}
    return data


def mock(case, key, delay):
    recorded = None if key == "review" else replay_transport(case)

    def send(request):
        if request.url.path == "/v1/chat/completions":
            time.sleep(delay)
        if recorded:
            return recorded.handle_request(request)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "mock"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [0] * 70})
        messages = json.loads(request.content)["messages"]
        # Deliberately wrong candidate, followed by a source-local correction.
        value = (
            dict(
                people=[[1, NAME, "1900-07-09", None]], parents=[], marriages=[], surname_changes=[]
            )
            if len(messages) == 1
            else dict(text="1 июля 1900 года", start=TEXT.index("1 июля"))
        )
        return httpx.Response(
            200,
            json=dict(
                choices=[dict(finish_reason="stop", message={"content": json.dumps(value)})],
                usage=dict(prompt_tokens=70, completion_tokens=30),
            ),
        )

    return httpx.MockTransport(send)


def measure(settings, documents, jobs, delay, run):
    def execute(entry):
        i, key = entry
        case = documents[key]
        request = ExtractionRequest(
            source_id="benchmark",
            document_id=f"run-{run}-{i}",
            page_id="page",
            input_version_id="v1",
            document_type="other",
            text=case["gold"]["text"],
        )
        client = QwenClient(
            settings, transport=mock(case, key, delay) if delay is not None else None
        )
        return key, SemanticExtractor(client).extract(request)

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=min(16, len(jobs))) as workers:
        output = list(workers.map(execute, enumerate(jobs)))
    elapsed = time.perf_counter() - started
    results = []
    for key, result in output:
        gold = documents[key]["gold"]
        result = ExtractionResult.model_validate_json(result.model_dump_json())
        rows = Rows()
        rows.projected(result)
        quality = dict(
            status="partial"
            if any(PARTIAL_NOTICE in s for s in result.limitations)
            else "complete",
            final=score(rows, gold),
            genealogy=score_graph(result, gold),
            evidence=evidence(result),
        )
        diag = result.diagnostics
        results.append(
            dict(
                case=key,
                passed=accepted(quality),
                people=len(result.mentions),
                facts=len(result.facts),
                edges=quality["genealogy"]["proposed"],
                categories=quality["final"]["categories"],
                reviewer=diag.review_calls,
                generations=diag.total_generation_calls or 0,
                prompt_tokens=diag.total_prompt_tokens,
                completion_tokens=diag.total_completion_tokens,
                stages=diag.semantic_stages,
            )
        )
    return dict(
        seconds=elapsed,
        passed=all(d["passed"] for d in results),
        calls=sum(d["generations"] for d in results),
        reviews=sum(d["reviewer"] for d in results),
        documents=results,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-pool", type=Path, help="Explicit network opt-in, JSON SemanticPool")
    parser.add_argument(
        "--archive", type=Path, help="Also run the large chronicle on live instances"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--copies", type=int, default=4)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--delay", type=float, default=0.25)
    args = parser.parse_args()
    if args.archive and not args.live_pool:
        parser.error("Use replay_semantic.py for the large offline archive")
    if min(args.runs, args.copies) < 1 or args.delay < 0 or args.output.exists():
        parser.error("Use positive counts, a nonnegative delay and a new output path")
    data = cases(args.archive)
    jobs = list(data) * args.copies
    delay = None if args.live_pool else args.delay
    with TemporaryDirectory() as tmp:
        if args.live_pool:
            pool = SemanticPool.model_validate_json(args.live_pool.read_bytes())
        else:
            pool = SemanticPool(
                database=Path(tmp) / "benchmark.db",
                endpoints=[
                    dict(
                        model="mock",
                        url=f"http://model-{i}.invalid",
                        context_tokens=65536,
                        max_tokens=8192,
                    )
                    for i in range(8)
                ],
            )
        profiles = [p.model_dump(exclude={"url"}) for p in pool.endpoints]
        if any(p != profiles[0] for p in profiles):
            parser.error("Benchmark requires identical model settings")
        report = dict(
            mode="live" if delay is None else "mock_replay",
            delay=delay,
            copies=args.copies,
            model=pool.endpoints[0].model,
            context=pool.endpoints[0].context_tokens,
            max_output=pool.endpoints[0].max_tokens,
            runs={},
        )
        for n in sorted({1, len(profiles), min(2, len(profiles)), min(4, len(profiles))}):
            cfg = pool.model_copy(update={"endpoints": pool.endpoints[:n]})
            settings = QwenSettings(semantic_pool=cfg)
            trials = [measure(settings, data, jobs, delay, f"{n}-{i}") for i in range(args.runs)]
            seconds = statistics.median(t["seconds"] for t in trials)
            if n == 1:
                baseline = seconds
            report["runs"][str(n)] = dict(
                median_seconds=seconds, speedup=baseline / seconds, trials=trials
            )
            print(
                n,
                round(seconds, 3),
                round(baseline / seconds, 3),
                [(t["calls"], t["reviews"], t["passed"]) for t in trials],
                flush=True,
            )
        all_runs = [t for item in report["runs"].values() for t in item["trials"]]
        report["passed"] = all(t["passed"] for t in all_runs)
        report["same_calls"] = len({(t["calls"], t["reviews"]) for t in all_runs}) == 1
        write_report(args.output, report)
        if not report["passed"] or not report["same_calls"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
