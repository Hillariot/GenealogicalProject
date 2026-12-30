"""Local-only comparison. Supply an isolated Qwen pool explicitly for live runs."""

import argparse
import ipaddress
import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx
from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_resume import ContinueSemantic, SemanticExhausted
from genealogy_extraction.semantic_v41 import DATES, RELATIONS, VALUES
from verify_semantic_v4 import PrivateLedger, check_nodes, evaluate, load, sha


def simulator():
    """Capacity experiment only. Accept all candidates, no invented rows or gold access."""

    def handle(req):
        path = req.url.path
        if path == "/slots":
            return httpx.Response(200, json=[{"is_processing": False}])
        data = json.loads(req.content)
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [0] * max(1, len(data["content"]) // 3)})
        content = data["messages"][0]["content"]
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": content})
        if path != "/v1/chat/completions":
            return httpx.Response(404)
        reply = {"rows": []}
        if content.startswith(("Semantic 4.1", "Semantic 4.2")):
            payload = json.loads(
                data["messages"][-1]["content"].removesuffix("\n/no_think").splitlines()[-1]
            )
            reply = {"confirmed": list(payload["candidates"])}
        return httpx.Response(
            200,
            json=dict(
                model=data["model"],
                choices=[
                    dict(
                        finish_reason="stop",
                        message=dict(role="assistant", content=json.dumps(reply)),
                    )
                ],
            ),
        )

    return httpx.MockTransport(handle)


def metrics(tp, fp, fn):
    return dict(
        tp=tp,
        fp=fp,
        fn=fn,
        precision=tp / (tp + fp) if tp + fp else None,
        recall=tp / (tp + fn) if tp + fn else None,
        f1=2 * tp / (2 * tp + fn + fp) if 2 * tp + fn + fp else None,
    )


def aggregate(rows):
    return metrics(*(sum(row[k] for row in rows) for k in ("tp", "fp", "fn")))


def score(result, case):
    gold = dict(
        case, categories=sorted(DATES | VALUES | RELATIONS | {f.predicate for f in result.facts})
    )
    raw = evaluate(result, gold, unique=True)
    by_type = raw["by_type"]
    hit = set(raw["matched"])
    gaps = case.get("gaps", [])
    return dict(
        scores=by_type,
        all=aggregate(list(by_type.values())),
        quotes_invalid=raw["bad_quotes"],
        homonym_merges=raw["homonym_merges"],
        gaps_found=sum(tuple(row) in hit for row in gaps),
        gaps_expected=len(gaps),
        gaps_missed=[i for i, f in enumerate(gaps, 1) if tuple(f) not in hit],
    )


def run_case(case, settings, wire):
    started = time.monotonic()
    pool = settings.semantic_pool
    ledger = PrivateLedger(pool, started + 1200)
    request = ExtractionRequest(
        source_id="offline",
        document_id="case",
        page_id="page",
        input_version_id=case["sha256"],
        document_type="other",
        text=case["text"],
    )

    def run():
        worker = SemanticExtractor(QwenClient(settings, transport=wire))
        worker.semantic_store = ledger
        return worker.extract(request)

    last = None
    stalled = 0
    for _ in range(pool.max_cycles):
        ledger.cycle += 1
        if ledger.seconds_left() <= 0:
            raise TimeoutError()
        try:
            result = run()
            break
        except ContinueSemantic:
            report = ledger.report()
            mark = (
                report.get("completed"),
                report.get("covered"),
                ledger.update(ledger.key, lambda r: len(r.get("rows", {}))),
            )
            stalled = stalled + 1 if mark == last else 0
            last = mark
            if stalled >= pool.max_stalled_cycles:
                raise SemanticExhausted("stalls") from None
    else:
        raise SemanticExhausted("cycles")
    elapsed = time.monotonic() - started
    report = ledger.report()
    replay = run()
    if (
        replay.facts != result.facts
        or replay.mentions != result.mentions
        or ledger.report()["reserved_calls"] != report["reserved_calls"]
    ):
        raise ValueError("Non-idempotent resume")
    d = result.diagnostics
    stage = "semantic_42" if settings.semantic_version == "4.2" else "semantic_41"
    return dict(
        chars=len(request.text),
        raw_facts=len(result.facts),
        cycles=ledger.cycle,
        seconds=round(elapsed, 3),
        complete=all(r.status == "completed" for r in result.reviews)
        and d.semantic_covered_chars == len(request.text),
        calls=report["reserved_calls"],
        usage=report["metrics"],
        review_diagnostics={
            k: v
            for k, v in d.semantic_stages.get(stage, {}).items()
            if not k.startswith(("decision_", "endpoint_"))
            and not k.removeprefix("additional_").split("_")[0].isdigit()
        },
        node_generation_ms={
            k: v
            for k, v in d.semantic_stages.get(stage, {}).items()
            if k.startswith("endpoint_") and k.endswith("_ms")
        },
        performance_target_seconds=(120 if len(request.text) <= 5000 else 300)
        if case.get("gaps")
        else None,
        replay_ok=True,
        **score(result, case),
    )


def summary(rows):
    types = {
        kind: aggregate([row["scores"][kind] for row in rows])
        for kind in sorted(DATES | VALUES | RELATIONS)
    }
    total = aggregate([r["all"] for r in rows])
    parents = aggregate([types[k] for k in ("parent", "biological_parent", "adoptive_parent")])
    passed = all(
        r["complete"] and not r["quotes_invalid"] and not r["homonym_merges"] for r in rows
    )
    passed &= all(
        (total[k] or 0) >= threshold
        for k, threshold in (("precision", 0.95), ("recall", 0.90), ("f1", 0.90))
    )
    passed &= all((s["recall"] or 0) >= 0.9 for s in (parents, types["spouse"]))
    speed_ok = all(
        r["performance_target_seconds"] is None or r["seconds"] <= r["performance_target_seconds"]
        for r in rows
    )
    return dict(
        all=total,
        by_type=types,
        parent_relations=parents,
        quality_and_completion_met=passed,
        performance_met=speed_ok if any(r["performance_target_seconds"] for r in rows) else None,
        thresholds_met=passed and speed_ok,
    )


def validate(case):
    if sha(case["text"]) != case["sha256"]:
        raise ValueError("Source changed")
    facts = set(map(tuple, case["facts"]))
    if len(facts) != len(case["facts"]) or not set(map(tuple, case.get("gaps", []))) <= facts:
        raise ValueError("Bad annotation")
    if any(
        k not in DATES | VALUES | RELATIONS
        or a not in case["mentions"]
        or (b is not None and b not in case["mentions"])
        for k, a, b, v in facts
    ):
        raise ValueError("Unknown gold anchor")
    if any(
        not 0 <= a < b <= len(case["text"])
        for ranges in case["mentions"].values()
        for a, b in ranges
    ):
        raise ValueError("Invalid annotation span")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--private", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument("--live-profiles", type=Path)
    parser.add_argument("--reservation", type=Path)
    args = parser.parse_args()
    os.environ.pop("GP_SEMANTIC_41", None)
    os.umask(0o077)
    private = load(args.private)
    fixtures = Path(__file__).parent / "tests/fixtures"
    blind = load(fixtures / "v41_blind.json")
    events = load(fixtures / "v41_events.json")
    if (
        len(private) != 2
        or sorted((len(c["text"]), len(c["gaps"])) for c in private) != [(4950, 3), (9855, 12)]
        or not blind
        or not events
    ):
        raise ValueError("Incomplete test set")
    for case in private + blind + events:
        validate(case)
    if args.simulate:
        profiles = [
            dict(url=f"http://host-{i}.invalid", model="fake", context_tokens=8192)
            for i in range(2)
        ]
        wire = simulator()
    else:
        if not args.reservation:
            raise ValueError("Dedicated endpoint reservation required")
        import fcntl

        lock = args.reservation.open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        profiles = load(args.live_profiles)
        for profile in profiles:
            host = ipaddress.ip_address(urlsplit(profile["url"]).hostname)
            if not (host.is_private and not host.is_link_local and not host.is_unspecified):
                raise ValueError("Local model IPs only")
        wire = httpx.HTTPTransport(trust_env=False, retries=0)
    with TemporaryDirectory() as td:
        passed = True
        for version in ("4.0", "4.1"):
            for name, cases in (("development", private), ("held_out", blind), ("events", events)):
                rows = []
                for idx, case in enumerate(cases, 1):
                    pool = SemanticPool(
                        endpoints=profiles, database=Path(td) / f"{version}-{name}-{idx}.db"
                    )
                    settings = QwenSettings(
                        semantic_pool=pool, semantic_version=version, review_max_calls=8
                    )
                    if not args.simulate:
                        check_nodes(pool.endpoints)
                    row = run_case(case, settings, wire)
                    rows.append(row)
                    print(
                        json.dumps(
                            dict(
                                version=version,
                                corpus=name,
                                case=idx,
                                simulated=args.simulate,
                                **row,
                            ),
                            allow_nan=False,
                        ),
                        flush=True,
                    )
                scores = summary(rows)
                if args.simulate:
                    scores.update(
                        quality_and_completion_met=None, performance_met=None, thresholds_met=None
                    )
                elif version == "4.1":
                    passed &= scores["thresholds_met"]
                print(
                    json.dumps(
                        dict(version=version, corpus=name, simulated=args.simulate, summary=scores),
                        allow_nan=False,
                    ),
                    flush=True,
                )
    if args.simulate:
        print('{"acceptance":"not_measured","mode":"empty_40_vs_confirm_all_41"}')
        return 0
    print(json.dumps(dict(acceptance="passed" if passed else "failed")))
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # Never log validation payloads, names, credentials or URLs.
        print(json.dumps(dict(acceptance="incomplete", error=type(exc).__name__)), file=sys.stderr)
        sys.exit(2)
