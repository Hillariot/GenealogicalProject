"""Run one private acceptance phase from a read-only PostgreSQL snapshot."""

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from urllib.parse import urlsplit

from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_benchmark import Rows, evidence, score, score_graph
from genealogy_extraction.semantic_resume import ContinueSemantic, SemanticExhausted
from genealogy_extraction.semantic_scheduler import Journal
from verify_semantic_v337 import GrammarTransport, PrivateLedger


class ProbeError(ValueError):
    """Safe, fixed diagnostic for an expected acceptance condition."""


def gold_document(path, request=None):
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    gold = data.get("gold", data)
    if request is not None and gold["text"] != request.text:
        raise ProbeError("Annotation source differs from the frozen source version")
    return gold


def frozen_seed(snapshot, request, settings):
    seed = deepcopy(snapshot["target"]["journal"])
    journal = Journal(
        SimpleNamespace(store=None, config=settings.semantic_pool, settings=settings), request
    )
    if seed["fingerprint"] not in [journal.key, *journal.compatible_keys]:
        raise ProbeError("Checkpoint fingerprint differs from the frozen request/settings")
    plan = seed["plan"]
    if len(plan) != 4 or plan[-1][:2] != [3902, 5183]:
        raise ProbeError("Expected the original four-window partition")
    for start, _, *_ in plan[:3]:
        row = seed["rows"].get(str(start), {})
        if row.get("state", {}).get("phase") != "completed" or not row.get("output"):
            raise ProbeError("Expected three completed sibling windows")
    if seed["rows"].get("3902", {}).get("rejected") != [3902, 5183]:
        raise ProbeError("Expected the original rejected final window")
    seed["retry_epoch"] += 1
    return seed


def projections(rows):
    people, facts = {}, {}
    for row in rows.values():
        if output := row.get("output"):
            people.update(output[1])
            facts.update(output[2])
    return people, facts


def verify_copy(ledger, seed):
    if not ledger.key:
        return None
    rows = ledger.update(ledger.key, lambda state: state.get("rows", {}))
    before_people, before_facts = projections(seed["rows"])
    after_people, after_facts = projections(rows)
    return {
        "same_fingerprint": ledger.key == seed["fingerprint"],
        "completed_sibling_rows_unchanged": all(
            rows.get(str(start)) == seed["rows"][str(start)] for start, _, *_ in seed["plan"][:3]
        ),
        "previous_facts": len(before_facts),
        "previous_mentions": len(before_people),
        "confirmed_facts_preserved": sum(
            after_facts.get(key) == value for key, value in before_facts.items()
        ),
        "confirmed_mentions_preserved": sum(
            after_people.get(key) == value for key, value in before_people.items()
        ),
    }


def safe_attempts(diagnostics):
    allowed = {
        "endpoint",
        "role",
        "window",
        "attempt",
        "retry_reason",
        "stage",
        "durations",
        "generation",
        "outcome",
        "seconds",
        "preflight_seconds",
        "http_status",
        "statuses",
        "response_complete",
        "exception",
        "schema_errors",
        "identity_errors",
    }
    return [
        {key: value for key, value in attempt.items() if key in allowed}
        for attempt in diagnostics.semantic_attempts or []
    ]


def run(args):
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    original = QwenSettings.model_validate(snapshot["qwen"])
    original_pool = original.semantic_pool
    if original_pool is None:
        raise ProbeError("Existing production Semantic pool required")
    endpoints = [p for p in original_pool.endpoints if urlsplit(p.url).port in {18183, 18184}]
    if {urlsplit(p.url).port for p in endpoints} != {18183, 18184} or len(endpoints) != 2:
        raise ProbeError("Expected the existing model endpoints on ports 18183 and 18184")
    request = ExtractionRequest.model_validate(snapshot["target"]["request"])
    if len(request.text) != 5183:
        raise ProbeError("Target length differs")
    seed = None
    if args.phase == "recover-window":
        seed = frozen_seed(snapshot, request, original)
    elif args.phase == "full-reference":
        if snapshot.get("reference"):
            request = ExtractionRequest.model_validate(snapshot["reference"]["request"])
        else:
            gold = gold_document(args.gold)
            if gold is None:
                raise ProbeError("Reference job or private gold fixture required")
            request = ExtractionRequest(
                source_id="private-reference",
                document_id="private-reference",
                page_id="page",
                input_version_id="v1",
                text=gold["text"],
                document_type="other",
            )
        if len(request.text) != 10672:
            raise ProbeError("Reference length differs")
    elif args.phase == "fresh-window":
        request = ExtractionRequest(
            source_id="private-window",
            document_id="private-window",
            page_id="page",
            input_version_id="v1",
            text=request.text[3902:5183],
            document_type="other",
        )
    gold = gold_document(args.gold, request) if args.phase != "fresh-window" else None
    old_calls, old_tokens, old_cycles = (
        (seed["calls"], seed["tokens"], seed["cycles"]) if seed else (0, 0, 0)
    )
    budget_before = {"calls": old_calls, "tokens": old_tokens, "cycles": old_cycles}
    local_calls = (
        1 if seed else min(2, args.max_calls) if args.phase == "fresh-window" else args.max_calls
    )
    calls = min(original_pool.max_job_calls - old_calls, local_calls)
    tokens = min(original_pool.max_job_tokens - old_tokens, args.max_tokens)
    cycles = min(original_pool.max_cycles - old_cycles, args.max_cycles)
    stalls = original_pool.max_stalled_cycles - (seed["stalls"] if seed else 0)
    for name, remaining in (
        ("calls", calls),
        ("tokens", tokens),
        ("cycles", cycles),
        ("stalls", stalls),
    ):
        if remaining <= 0:
            return {
                "phase": args.phase,
                "status": "budget_" + name,
                "new_generations": 0,
                "source_chars": len(request.text),
                "budget_before": budget_before,
                "acceptance": False,
            }

    started = monotonic()
    transport = GrammarTransport() if args.schema else None
    try:
        with TemporaryDirectory(prefix="semantic-live-", dir=args.private_dir) as directory:
            pool = SemanticPool.model_validate(
                {
                    **original_pool.model_dump(),
                    "endpoints": endpoints,
                    "redis_env": None,
                    "database": Path(directory) / "ledger.sqlite",
                    "max_calls": min(original_pool.max_calls, calls),
                    "max_tokens": min(original_pool.max_tokens, tokens),
                    "max_job_calls": old_calls + calls,
                    "max_job_tokens": old_tokens + tokens,
                    "max_cycles": cycles,
                    "deadline_seconds": min(original_pool.deadline_seconds, args.deadline),
                }
            )
            settings = original.model_copy(
                update={
                    "semantic_pool": pool,
                    "raw_response_directory": args.capture,
                    "raw_response_ttl_seconds": args.capture_ttl,
                }
            )
            ledger = PrivateLedger(pool, started + args.deadline, seed)
            result = None
            status = "deadline"
            active_seconds = 0.0
            for cycle in range(1, cycles + 1):
                if ledger.seconds_left() <= 0:
                    break
                ledger.cycle = cycle
                provider = SemanticExtractor(QwenClient(settings, transport=transport))
                provider.semantic_store = ledger
                cycle_start = monotonic()
                try:
                    result = provider.extract(request)
                    status = "finished"
                    break
                except ContinueSemantic:
                    status = "continuation_limit"
                except SemanticExhausted as exc:
                    status = "budget_" + exc.reason
                    break
                finally:
                    active_seconds += monotonic() - cycle_start
            report = {
                "phase": args.phase,
                "mode": "json_schema" if args.schema else "json_object",
                "status": status,
                "source_chars": len(request.text),
                "seconds": monotonic() - started,
                "cycles": ledger.cycle,
                "budget_before": budget_before,
                "active_seconds": active_seconds,
                "budget": ledger.report(),
                "copy": verify_copy(ledger, seed) if seed else None,
                "acceptance": False,
            }
            if report["budget"]["metrics"].get("generation_calls"):
                for metric in ("prompt_tokens", "completion_tokens"):
                    if not report["budget"]["metrics"].get(metric):
                        report["budget"]["metrics"][metric] = None
            report["new_generations"] = report["budget"]["metrics"].get("generation_calls", 0)
            report["new_reserved_calls"] = max(0, report["budget"]["reserved_calls"] - old_calls)
            report["new_reserved_tokens"] = max(0, report["budget"]["reserved_tokens"] - old_tokens)
            if args.phase == "fresh-window":
                report["source_range"] = [3902, 5183]
            if transport:
                report["http_statuses"] = dict(transport.statuses)
            if not result:
                return report
            diagnostics = result.diagnostics
            if not diagnostics or diagnostics.effective_mode != "semantic":
                report["status"] = "semantic_fallback"
                return report
            coverage = diagnostics.semantic_covered_chars
            report.update(
                status="complete" if coverage == len(request.text) else "partial",
                covered=coverage,
                progress=(diagnostics.semantic_stages or {}).get("coverage", {}),
                parent_edges=sum(f.predicate == "parent" for f in result.facts),
                spouse_edges=sum(f.predicate == "spouse" for f in result.facts),
                rejected_by_reason=dict(
                    Counter(
                        d["reason"]
                        for d in diagnostics.semantic_decisions or []
                        if d["decision"] in {"absent", "contradiction", "ambiguous"}
                    )
                ),
                mentions=len(result.mentions),
                facts=len(result.facts),
                links=sum(f.predicate in {"parent", "spouse"} for f in result.facts),
                restored_completed=(diagnostics.semantic_stages or {})
                .get("checkpoint", {})
                .get("restored_completed", 0),
                reasons=diagnostics.reason_counts,
                terminations=diagnostics.termination_counts,
                evidence=evidence(result),
                attempts=safe_attempts(diagnostics),
                windows=[
                    {
                        "bounds": [review.context[0].start, review.context[0].end],
                        "status": review.status,
                        "termination": review.termination_reason,
                        "issues": review.issues,
                        "identity_issues": review.semantic_window.pending_issues
                        if review.semantic_window
                        else [],
                    }
                    for review in result.reviews
                    if review.context
                ],
            )
            technically_complete = coverage == len(request.text)
            if seed:
                copied = report["copy"]
                technically_complete &= bool(
                    copied
                    and copied["same_fingerprint"]
                    and copied["completed_sibling_rows_unchanged"]
                    and copied["confirmed_facts_preserved"] == copied["previous_facts"]
                    and copied["confirmed_mentions_preserved"] == copied["previous_mentions"]
                    and report["restored_completed"] == 3
                    and report["new_generations"] == 1
                )
            report["technical_acceptance"] = technically_complete
            if gold:
                rows = Rows()
                rows.projected(result)
                graph = score_graph(result, gold)
                metrics = [graph["graph"][category] for category in ("parents", "marriages")]
                tp, fp, fn = (sum(m[name] for m in metrics) for name in ("tp", "fp", "fn"))
                precision = tp / (tp + fp) if tp + fp else None
                recall = tp / (tp + fn) if tp + fn else None
                report["quality"] = {
                    "tp": tp,
                    "fp": fp,
                    "fn": fn,
                    "precision": precision,
                    "recall": recall,
                    "graph": graph,
                    "facts": score(rows, gold),
                }
                report["acceptance"] = (
                    technically_complete
                    and precision == 1.0
                    and recall is not None
                    and recall >= 0.9
                    and report["seconds"] <= 300
                )
            elif args.phase == "fresh-window":
                report["acceptance"] = technically_complete
            else:
                report["quality"] = None
                report["quality_status"] = "requires_private_gold"
            return report
    finally:
        if transport:
            transport.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument(
        "--phase",
        choices=["recover-window", "fresh-window", "full-target", "full-reference"],
        required=True,
    )
    parser.add_argument("--private-dir", type=Path, required=True)
    parser.add_argument("--gold", type=Path)
    parser.add_argument("--max-calls", type=int, default=16)
    parser.add_argument("--max-tokens", type=int, default=200000)
    parser.add_argument("--max-cycles", type=int, default=4)
    parser.add_argument("--deadline", type=float, default=300)
    parser.add_argument("--schema", action="store_true")
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--capture-ttl", type=int, default=3600)
    args = parser.parse_args()
    try:
        report = run(args)
    except ProbeError as exc:
        print(json.dumps({"phase": args.phase, "status": "error", "reason": str(exc)}))
        raise SystemExit(2) from None
    except Exception as exc:
        print(json.dumps({"phase": args.phase, "status": "error", "exception": type(exc).__name__}))
        raise SystemExit(2) from None
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report["acceptance"] else 1)


if __name__ == "__main__":
    main()
