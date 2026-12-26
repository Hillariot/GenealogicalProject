"""Opt-in real Nemotron acceptance with a disposable, private SQLite journal."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import httpx
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_benchmark import Rows, evidence, score, score_graph
from genealogy_extraction.semantic_contract import PROMPT
from genealogy_extraction.semantic_queue import Store
from genealogy_extraction.semantic_resume import ContinueSemantic, SemanticExhausted


class PrivateLedger(Store):
    def __init__(self, config, deadline, seed=None):
        super().__init__(config)
        self.config = config
        self.deadline = deadline
        self.retry_epoch = 0
        self.cycle = 0
        self.splits = 0
        self.key = None
        self.seed = seed
        if seed:
            self.retry_epoch = seed["retry_epoch"]
            self.splits = seed["splits"]

    def seconds_left(self):
        return max(0, self.deadline - monotonic())

    def open(self, key, compatible_keys=()):
        if self.key is None:
            self.key = self.seed["fingerprint"] if self.seed else key
        if self.seed:
            seed = self.seed
            self.update(
                self.key,
                lambda state: state.update(
                    plan=seed["plan"], rows=seed["rows"], calls=seed["calls"], tokens=seed["tokens"]
                ),
            )
            self.seed = None
        return self.update(
            self.key, lambda state: (state.get("plan"), list(state.get("rows", {}).values()))
        )

    def reserve(self, tokens, role):
        def reserve(state):
            if state.get("calls", 0) >= self.config.max_job_calls:
                raise SemanticExhausted("calls")
            if state.get("tokens", 0) + tokens > self.config.max_job_tokens:
                raise SemanticExhausted("tokens")
            state["calls"] = state.get("calls", 0) + 1
            state["tokens"] = state.get("tokens", 0) + tokens

        self.update(self.key, reserve)

    def save(self, rows, plan, progress):
        self.splits = progress.get("splits", self.splits)

        def write(state):
            if plan is not None:
                state["plan"] = plan
            state.setdefault("rows", {}).update(rows)
            state["progress"] = progress
            state.setdefault("cycles", {})[str(self.cycle)] = progress["metrics"]

        self.update(self.key, write)

    def report(self):
        if self.key is None:
            return {
                "reserved_calls": 0,
                "reserved_tokens": 0,
                "metrics": {},
                "completed": 0,
                "total": 0,
            }
        state = self.update(self.key, lambda state: state)
        totals = Counter()
        for metrics in state.get("cycles", {}).values():
            totals.update(
                {
                    key: metrics.get(key, 0)
                    for key in (
                        "generation_calls",
                        "prompt_tokens",
                        "completion_tokens",
                        "generation_seconds",
                    )
                }
            )
        return {
            "reserved_calls": state.get("calls", 0),
            "reserved_tokens": state.get("tokens", 0),
            "metrics": dict(totals),
            "completed": state.get("progress", {}).get("completed", 0),
            "total": state.get("progress", {}).get("total", 0),
            "covered": state.get("progress", {}).get("covered", 0),
            "facts": state.get("progress", {}).get("facts", 0),
            "links": state.get("progress", {}).get("links", 0),
            "reasons": state.get("progress", {}).get("reason_counts", {}),
        }


def named_schema():
    properties = {}
    for field, length, limit in (
        ("people", 3, 250),
        ("parents", 2, 500),
        ("marriages", 3, 250),
        ("surname_changes", 2, 250),
    ):
        value = {"type": "string"}
        if field in {"people", "marriages"}:
            value = {"anyOf": [value, {"type": "null"}]}
        properties[field] = {
            "type": "array",
            "maxItems": limit,
            "items": {"type": "array", "minItems": length, "maxItems": length, "items": value},
        }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


class GrammarTransport(httpx.HTTPTransport):
    """Request real llama.cpp schema-constrained output only in this probe."""

    def __init__(self):
        super().__init__()
        self.statuses = Counter()

    def handle_request(self, request):
        if request.url.path == "/v1/chat/completions":
            payload = json.loads(request.read())
            if payload["messages"][0]["content"].startswith(PROMPT):
                payload["response_format"] = {"type": "json_schema", "schema": named_schema()}
                headers = {
                    key: value for key, value in request.headers.items() if key != "content-length"
                }
                request = httpx.Request(
                    request.method,
                    request.url,
                    headers=headers,
                    json=payload,
                    extensions=request.extensions,
                )
            response = super().handle_request(request)
            self.statuses[response.status_code] += 1
            return response
        return super().handle_request(request)

    def close(self):
        # QwenClient opens one Client per call; leave the shared live
        # transport open until every call in this experiment has finished.
        pass

    def shutdown(self):
        super().close()


def outside_repository(path):
    path = path.resolve()
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise ValueError("Private experiment directory must be outside the repository")
    return path


def run(args):
    data = json.loads(args.fixture.read_text(encoding="utf-8"))
    if args.case:
        data = data[args.case]
    gold = data["gold"] if "gold" in data else data
    request = ExtractionRequest(
        source_id="private-replay",
        document_id="private-replay",
        page_id="page",
        input_version_id="v1",
        document_type="other",
        text=gold["text"],
    )
    saved = None
    if args.checkpoint:
        saved = ExtractionResult.model_validate_json(args.checkpoint.read_bytes())
        if saved.request.text != request.text:
            raise ValueError("Checkpoint source differs from the annotated document")
        request = saved.request
    capture = outside_repository(args.capture) if args.capture else None
    root = outside_repository(args.private_dir)
    started = monotonic()
    transport = GrammarTransport() if args.schema else None
    try:
        with TemporaryDirectory(prefix="semantic-live-", dir=root) as work:
            pool = SemanticPool(
                database=Path(work) / "journal.sqlite",
                endpoints=[
                    dict(
                        url=url,
                        model=args.model,
                        context_tokens=args.context,
                        max_tokens=args.output_tokens,
                        timeout_seconds=args.http_timeout,
                    )
                    for url in args.url
                ],
                window_max_chars=args.window_chars,
                max_calls=args.max_calls,
                max_job_calls=args.max_calls,
                max_tokens=args.max_tokens,
                max_job_tokens=args.max_tokens,
                max_cycles=args.max_cycles,
                deadline_seconds=args.deadline,
                retries=0,
            )
            settings = QwenSettings(
                semantic_pool=pool,
                review_max_calls=args.review_calls,
                raw_response_directory=capture,
                raw_response_ttl_seconds=args.capture_ttl,
            )
            ledger = PrivateLedger(pool, started + args.deadline)
            reports = []
            result = None
            status = "complete"
            for epoch in range(2 if args.retry else 1):
                ledger.retry_epoch = epoch
                while ledger.cycle < args.max_cycles and ledger.seconds_left() > 0:
                    ledger.cycle += 1
                    provider = SemanticExtractor(QwenClient(settings, transport=transport))
                    provider.semantic_store = ledger
                    provider.resume_from = saved
                    saved = None
                    try:
                        result = provider.extract(request)
                    except ContinueSemantic:
                        continue
                    except SemanticExhausted as error:
                        status = "budget_" + error.reason
                        break
                    diagnostics = result.diagnostics
                    partial = diagnostics.semantic_covered_chars != len(request.text)
                    status = "partial" if partial else "complete"
                    rows = Rows()
                    rows.projected(result)
                    reports.append(
                        {
                            "epoch": epoch,
                            "status": status,
                            "covered": diagnostics.semantic_covered_chars,
                            "generation_calls": diagnostics.total_generation_calls,
                            "restored_completed": diagnostics.semantic_stages["checkpoint"][
                                "restored_completed"
                            ],
                            "final": score(rows, gold),
                            "graph": score_graph(result, gold),
                            "evidence": evidence(result),
                            "termination_counts": diagnostics.termination_counts,
                        }
                    )
                    break
                else:
                    status = "budget_cycles" if ledger.cycle >= args.max_cycles else "deadline"
                if status != "partial":
                    break
            return {
                "status": status,
                "mode": "json_schema" if args.schema else "json_object",
                "chars": len(request.text),
                "seconds": monotonic() - started,
                "reports": reports,
                "budget": ledger.report(),
                "http_statuses": dict(transport.statuses) if transport else None,
            }
    finally:
        if transport:
            transport.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True, help="Private annotated gold JSON")
    parser.add_argument("--case", help="Optional key in the fixture")
    parser.add_argument("--checkpoint", type=Path, help="Private copy of the extraction artifact")
    parser.add_argument(
        "--private-dir",
        type=Path,
        required=True,
        help="Existing private directory outside the repository",
    )
    parser.add_argument(
        "--url",
        action="append",
        required=True,
        help="Explicit llama.cpp origin; repeat for multiple nodes",
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--context", type=int, required=True)
    parser.add_argument("--output-tokens", type=int, required=True)
    parser.add_argument("--window-chars", type=int)
    parser.add_argument("--max-calls", type=int, default=12)
    parser.add_argument(
        "--max-tokens", type=int, default=200000, help="Aggregate reserved token budget"
    )
    parser.add_argument("--max-cycles", type=int, default=4)
    parser.add_argument("--deadline", type=float, default=300)
    parser.add_argument("--http-timeout", type=float, default=120)
    parser.add_argument("--review-calls", type=int, default=2)
    parser.add_argument(
        "--retry", action="store_true", help="One explicit corrective epoch if partial"
    )
    parser.add_argument(
        "--schema", action="store_true", help="Probe real llama.cpp JSON Schema constraint"
    )
    parser.add_argument(
        "--capture", type=Path, help="Opt-in private POSIX capture directory outside the repository"
    )
    parser.add_argument("--capture-ttl", type=int, default=3600)
    args = parser.parse_args()
    try:
        report = run(args)
    except Exception as exc:
        print(json.dumps({"status": "error", "exception": type(exc).__name__}), file=sys.stderr)
        raise SystemExit(2) from None
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
