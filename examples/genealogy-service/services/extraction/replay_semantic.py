"""Replay saved Semantic windows through the API and C-04 with no network or model."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from genealogy_api import pipeline
from genealogy_api.config import Settings
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings
from genealogy_extraction.semantic import window_grounding
from genealogy_extraction.semantic_benchmark import Rows, score, score_graph, write_report
from genealogy_extraction.semantic_benchmark import evidence as span_quality
from genealogy_extraction.semantic_contract import PROMPT, SemanticResponse


def replay(text, windows, *, pool=None, resume=False):
    pending = {}
    for window in windows:
        (bounds,) = window["context"]
        prompt = PROMPT + text[bounds["start"] : bounds["end"]]
        pending[prompt] = window["candidates"]

    def handle(request):
        body = json.loads(request.content)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": body["messages"][0]["content"]})
        if request.url.path == "/tokenize":
            # Simulate the context limit only. These are not measured token counts.
            return httpx.Response(
                200, json={"tokens": [1] * (64 if body["content"] in pending else 5000)}
            )
        if request.url.path != "/v1/chat/completions":
            raise AssertionError(request.url.path)
        answer = pending.pop(body["messages"][0]["content"])
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(answer, ensure_ascii=False)},
                    }
                ]
            },
        )

    request = ExtractionRequest(
        source_id="source",
        document_id="replay",
        page_id="page",
        input_version_id="v1",
        document_type="other",
        text=text,
    )
    qwen = QwenSettings(
        url="http://local.invalid", context_tokens=4096, max_tokens=2048, semantic_pool=pool
    )
    settings = Settings(
        postgres_password="test", qwen=qwen, nlp_extraction_mode="semantic", _env_file=None
    )
    client = QwenClient(qwen, transport=httpx.MockTransport(handle))
    with patch.object(pipeline, "qwen_client", return_value=client):
        if resume:
            from benchmark_resume import LocalLedger
            from genealogy_extraction.semantic_resume import ContinueSemantic

            for _ in range(len(windows) + 2):
                try:
                    result = pipeline.extract_page(
                        request, settings=settings, semantic_store=LocalLedger(qwen.semantic_pool)
                    )
                    break
                except ContinueSemantic:
                    continue
            else:
                raise ValueError("Replay did not converge")
        else:
            result = pipeline.extract_page(request, settings=settings)
    if pending or not pipeline.automatic_relationship_input(result):
        raise ValueError("Saved windows differ from the production route")
    return ExtractionResult.model_validate_json(result.model_dump_json())


def reference(data):
    ids = {p["id"]: i for i, p in enumerate(data["people"], 1)}
    return {
        "people": [(p["name"], p["birth_date"], p["birth_place"]) for p in data["people"]],
        "parents": [(ids[r["child_id"]], ids[r["parent_id"]]) for r in data["parents"]],
        "marriages": [(*(ids[i] for i in r["spouses"]), r["date"]) for r in data["marriages"]],
        "surname_changes": [(ids[r["person_id"]], r["surname"]) for r in data["surname_changes"]],
    }


def evaluate(archive, *, pool=None, resume=False):
    with ZipFile(archive) as source:
        text = source.read("genealogy_large_test.txt").decode("utf-8-sig")
        windows = json.loads(source.read("semantic-large-candidates.json"))
        result = replay(text, windows, pool=pool, resume=resume)
        data = json.loads(source.read("genealogy_large_gold.json"))
    if data["text_sha256"] != hashlib.sha256(text.encode()).hexdigest():
        raise ValueError("Gold belongs to another text")
    gold = reference(data)
    raw, final = Rows(), Rows()
    final.projected(result)
    rejected = []
    evidence = []
    for review in result.reviews:
        state = review.semantic_window
        raw.numeric(SemanticResponse.model_validate(state.candidates), state.start)
        ground, proofs, issues, _ = window_grounding(result.request, state, lambda: None)
        for proof in proofs:
            evidence.append(
                dict(
                    window=state.start,
                    subject=proof.subject,
                    predicate=proof.predicate,
                    related=proof.related,
                    start=proof.start,
                    end=proof.end,
                    normalized=proof.key in ground.repairs,
                )
            )
        for i, issue in enumerate(issues):
            if i not in state.corrected:
                rejected.append(
                    [state.start, issue.subject, issue.predicate, issue.related, issue.state]
                )
    genealogy = score_graph(result, gold)
    projected = sum(f.predicate in {"parent", "spouse"} for f in result.facts)
    return {
        "source": "offline_candidate_replay",
        "sha256": data["text_sha256"],
        "partial": pipeline.incomplete_extraction(result),
        "raw": score(raw, gold),
        "final": score(final, gold),
        "counts": Counter(f.predicate for f in result.facts),
        "genealogy": genealogy,
        "flow": {
            "projected_edges": projected,
            "adapter_losses": projected - genealogy["adapter_linked"],
            "graph_edges": genealogy["proposed"],
            "preserved_repeats": sum(len(r.mentions) for r in result.reviews),
        },
        "proofs": evidence,
        "spans": span_quality(result),
        "rejected": rejected,
        "diagnostics": result.diagnostics.model_dump(mode="json", exclude_none=True),
    }


def passed(report):
    graph = report["genealogy"]
    scores = report["final"]["categories"]
    edges = scores["marriages"]["tp"] + scores["parents"]["tp"]
    return (
        not report["partial"]
        and not graph["truncated"]
        and not report["rejected"]
        and all(
            m["fp"] == m["fn"] == 0
            for stage in (scores, graph["adapter"], graph["graph"])
            for m in stage.values()
        )
        and graph["proposed"]
        == graph["exact_relationship_evidence"]
        == graph["adapter_linked"]
        == edges
        and not graph["adapter_unlinked"]
        and graph["graph_nodes"] == scores["people"]["tp"]
        and report["raw"]["identity"]["repeated_mentions"] == report["flow"]["preserved_repeats"]
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument(
        "--instances",
        type=int,
        choices=[1, 2, 4],
        help="Exercise Semantic v3 on saved windows (default v2)",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Reopen the private window ledger after every generation",
    )
    args = parser.parse_args()
    if args.resume and not args.instances:
        parser.error("--resume requires --instances")
    if args.archive.resolve() == args.report.resolve():
        parser.error("Choose a separate output file")
    with TemporaryDirectory() as work:
        pool = None
        if args.instances:
            pool = dict(
                database=Path(work) / "scheduler.db",
                endpoints=[
                    dict(url=f"http://mock-{i}.invalid", context_tokens=4096, max_tokens=2048)
                    for i in range(args.instances)
                ],
            )
        if args.resume:
            pool["max_calls"] = 1
        report = evaluate(args.archive, pool=pool, resume=args.resume)
    report["passed"] = passed(report)
    write_report(args.report, report)
    for key in ("partial", "counts", "final", "genealogy"):
        print(key, report[key])
    print("rejected", Counter((row[2], row[4]) for row in report["rejected"]))
    if not report["passed"]:
        raise SystemExit(1)
