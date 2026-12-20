"""Offline only. Re-ground archived candidates and measure window scheduling."""

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

import httpx
from genealogy_extraction.benchmark import metrics
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.qwen_extraction import PARTIAL_NOTICE
from genealogy_extraction.semantic import SemanticExtractor, Window
from genealogy_extraction.semantic_benchmark import Rows, score, score_graph, write_report
from genealogy_extraction.semantic_contract import PROMPT
from genealogy_extraction.semantic_scheduler import plan
from replay_semantic import reference


def quality(result, gold):
    rows = Rows()
    rows.projected(result)
    categories = score(rows, gold)["categories"]
    graph = score_graph(result, gold)

    def total(items):
        return metrics(*(sum(item[k] for item in items) for k in ("tp", "fp", "fn")))

    return dict(
        people=categories.pop("people"),
        facts=total(categories.values()),
        links=total([graph["graph"][k] for k in ("parents", "marriages")]),
        exact_links=graph["exact_relationship_evidence"],
        partial=any(s.startswith(PARTIAL_NOTICE) for s in result.limitations),
        reasons=result.diagnostics.reason_counts,
        calls=result.diagnostics.total_generation_calls or 0,
        reviews=result.diagnostics.review_calls,
        seconds=result.diagnostics.semantic_seconds,
    )


def reverify(saved, pool):
    """Keep only the raw candidate rows and absolute source bounds, never approvals."""

    def forbidden(_):
        raise AssertionError("Reverification must not request a generation")

    settings = QwenSettings(semantic_pool=pool, review_max_calls=0)
    worker = SemanticExtractor(QwenClient(settings, transport=httpx.MockTransport(forbidden)))
    reviews = []
    for r in saved.reviews:
        s = r.semantic_window
        if not s:
            raise ValueError("Missing archived window")
        state = s.model_copy(update=dict(version="2", phase="extracted", checked=[], corrected=[]))
        reviews.append(
            worker.window_review(
                saved.request, Window(s.start, s.end), state=state, reason="grounding_cancelled"
            )
        )
    worker.resume_from = saved.model_copy(
        update=dict(
            mentions=[],
            facts=[],
            spans=[],
            locations=[],
            reviews=reviews,
            diagnostics=None,
        )
    )
    return worker.extract(saved.request)


def sweep_request(request, pool, runs):
    """Measure machinery only. A changed prompt has no recorded model response."""
    text = request.text
    results = {}
    for target in (2048, 4096, 6144, 8192, 24000):
        windows = list(plan(text, [Window(0, len(text))], pool.endpoints, target))
        sizes = [w.end - w.context_start(text) for w in windows]
        settings = QwenSettings(semantic_pool=pool.model_copy(update={"window_max_chars": target}))

        def handle(request):
            body = json.loads(request.content)
            if request.url.path == "/apply-template":
                return httpx.Response(200, json={"prompt": body["messages"][0]["content"]})
            if request.url.path == "/tokenize":
                return httpx.Response(200, json={"tokens": [0] * 70})
            assert request.url.path == "/v1/chat/completions"
            assert body["messages"][0]["content"].startswith(PROMPT)
            assert body["max_tokens"] == pool.endpoints[0].max_tokens
            empty = dict(people=[], parents=[], marriages=[], surname_changes=[])
            return httpx.Response(
                200,
                json={
                    "choices": [dict(finish_reason="stop", message={"content": json.dumps(empty)})]
                },
            )

        worker = SemanticExtractor(QwenClient(settings, transport=httpx.MockTransport(handle)))
        timings = []
        for _ in range(runs):
            started = perf_counter()
            result = worker.extract(request)
            timings.append(perf_counter() - started)
            assert result.diagnostics.total_generation_calls == len(windows)
            assert result.diagnostics.semantic_covered_chars == len(text)
        results["unlimited" if target == 24000 else target] = dict(
            mock_calls=len(sizes), chars=sizes, median_seconds=median(timings)
        )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if args.runs < 1 or args.output.exists():
        parser.error("Use a positive run count and a new output path")
    saved = ExtractionResult.model_validate_json(args.artifact.read_bytes())
    with ZipFile(args.archive) as source:
        data = json.loads(source.read("genealogy_large_gold.json"))
        if source.read("genealogy_large_test.txt").decode("utf-8-sig") != saved.request.text:
            raise ValueError("Archived input differs")
    if hashlib.sha256(saved.request.text.encode()).hexdigest() != data["text_sha256"]:
        raise ValueError("Wrong reference document")
    gold = reference(data)
    with TemporaryDirectory() as tmp:
        pool = SemanticPool(
            database=Path(tmp) / "pool.db",
            checkpoint_ttl=0,
            endpoints=[
                dict(url=f"http://mock-{i}.invalid", context_tokens=65536, max_tokens=2048)
                for i in range(2)
            ],
        )
        timings = []
        for _ in range(args.runs):
            started = perf_counter()
            result = reverify(saved, pool)
            timings.append(perf_counter() - started)
        report = dict(
            text_sha256=data["text_sha256"],
            chars=len(saved.request.text),
            original=quality(saved, gold),
            replay=quality(result, gold),
            merges=result.diagnostics.semantic_stages["document_identity"],
            median_replay_seconds=median(timings),
            empty_response_scheduler_only=sweep_request(saved.request, pool, args.runs),
        )
    write_report(args.output, report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
