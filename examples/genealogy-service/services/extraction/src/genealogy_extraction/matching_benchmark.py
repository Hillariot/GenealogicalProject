"""Replay the same reviewed pair inputs through both Qwen matching policies."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter

from genealogy_extraction.benchmark import metrics
from genealogy_extraction.benchmark_audit import telemetry_summary
from genealogy_extraction.evidence_values import normalized_name
from genealogy_extraction.qwen import (
    QwenClient,
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenSettings,
    QwenUnavailable,
)
from genealogy_extraction.qwen_matching import assess_pair, assess_pair_baseline


def load_pairs(path, gold_path):
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["version"] != 1:
        raise ValueError("Unsupported identity evaluation manifest")
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    sources = {case["id"]: case["text"] for case in gold["cases"]}
    records = {pid: _pair_record(pid, item, sources) for pid, item in manifest["records"].items()}
    cases = manifest["pairs"]
    ids = {case["id"] for case in cases}
    if len(ids) != len(cases) or not cases:
        raise ValueError("Pair IDs must be unique and the suite must not be empty")
    for case in cases:
        if (
            case["left"] == case["right"]
            or not {case["left"], case["right"]} <= records.keys()
            or case["expected"] not in {"same_person", "different_person", "uncertain"}
            or not case["group"]
        ):
            raise ValueError(f"Invalid pair {case['id']}")
    return [(case, records[case["left"]], records[case["right"]]) for case in cases]


def _pair_record(pid, item, sources):
    real = "gold_case" in item
    source = "kozlovka-excerpt" if real else "synthetic-identity"
    text = sources[item["gold_case"]] if real else item["text"]
    refs = {
        "source_id": source,
        "document_id": item.get("document", source),
        "page_id": item.get("page", pid),
    }
    entries = {}
    name = item["name"]
    rows = [(pid, "name", normalized_name(name), name, name, "exact"), *item["facts"]]
    for key, predicate, value, raw, quote, precision in rows:
        if not raw or raw not in quote or quote not in text or key in entries:
            raise ValueError(f"Invalid pair source annotation for {pid}")
        entries[key] = {
            "predicate": predicate,
            "value": {"value": value, "original": raw, "precision": precision},
            "source_refs": [{**refs, "quote": quote}],
        }
    return {"mention_id": pid, "name_variants": [], "archive": None, "evidence": entries}


def pair_metrics(rows, field):
    table = Counter((x["expected"], x[field]) for x in rows)
    tp = table["same_person", "same_person"]
    fp = table["different_person", "same_person"]
    fn = sum(
        n
        for (actual, verdict), n in table.items()
        if actual == "same_person" and verdict != "same_person"
    )
    return {
        **metrics(tp, fp, fn),
        "cases": len(rows),
        "labelled_binary": sum(row["expected"] != "uncertain" for row in rows),
        "insufficient_evidence_cases": sum(row["expected"] == "uncertain" for row in rows),
        "false_merges": fp,
        "missed_matches": fn,
        "uncertain_calls": sum(n for (_, verdict), n in table.items() if verdict == "uncertain"),
        "wrong_definitive_on_uncertain_gold": sum(
            n
            for (actual, verdict), n in table.items()
            if actual == "uncertain" and verdict in {"same_person", "different_person"}
        ),
        "errors": sum(n for (_, verdict), n in table.items() if verdict == "error"),
        "confusion": {
            f"{actual}/{verdict}": count for (actual, verdict), count in sorted(table.items())
        },
    }


def replay(cases, judge, client, repeats, events):
    trials = []
    samples = []
    for _ in range(repeats):
        for case, left, right in cases:
            received = []
            started = perf_counter()
            try:
                assessment = judge(client, left, right, observe=received.append)
                final = assessment["decision"]
                error = None
            except (QwenContextExceeded, QwenInvalidOutput, QwenUnavailable) as exc:
                final, error = "error", type(exc).__name__
            samples.append(perf_counter() - started)
            trials.append(
                {
                    **case,
                    "raw": received[0] if received else "error",
                    "final": final,
                    "error": error,
                }
            )
    return {
        "model": pair_metrics(trials, "raw"),
        "verified": pair_metrics(trials, "final"),
        "per_group": {
            group: pair_metrics([row for row in trials if row["group"] == group], "final")
            for group in sorted({row["group"] for row in trials})
        },
        "verification_changes": {
            "wrong_raw_decisions": sum(x["raw"] != x["expected"] for x in trials),
            "correct_raw_rejected": sum(x["raw"] == x["expected"] != x["final"] for x in trials),
            "wrong_raw_corrected": sum(x["raw"] != x["expected"] == x["final"] for x in trials),
            "rejected_response_with_decision": sum(
                x["raw"] != "error" and x["final"] == "error" for x in trials
            ),
        },
        "median_seconds_per_pair": median(samples),
        "p95_seconds_per_pair": quantiles(samples, n=100, method="inclusive")[94]
        if len(samples) > 1
        else samples[0],
        "requests": telemetry_summary(events),
        "trials": trials,
    }


def run(pairs, gold, settings, repeats):
    cases = load_pairs(pairs, gold)
    report = {
        "pairs": len(cases),
        "repeats": repeats,
        "pairs_sha256": hashlib.sha256(pairs.read_bytes()).hexdigest(),
        "gold_sha256": hashlib.sha256(gold.read_bytes()).hexdigest(),
        "settings": settings.model_dump(exclude={"url"}),
        "excluded_values": 0,
        "pairs_with_existing_excerpt": sum(
            any(
                side["evidence"][side["mention_id"]]["source_refs"][0]["source_id"]
                == "kozlovka-excerpt"
                for side in (left, right)
            )
            for _, left, right in cases
        ),
    }
    # One warm-up per policy. An unusable model reply is included as an error in the measured trials.
    for label, judge in (("before", assess_pair_baseline), ("after", assess_pair)):
        events = []
        client = QwenClient(settings, telemetry=events.append)
        try:
            judge(client, cases[0][1], cases[0][2])
        except (QwenContextExceeded, QwenInvalidOutput):
            pass
        events.clear()
        report[label] = replay(cases, judge, client, repeats, events)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", required=True, type=Path)
    parser.add_argument("--gold", required=True, type=Path)
    parser.add_argument("--qwen-url", required=True)
    parser.add_argument("--model", default="qwen3-8b")
    parser.add_argument("--context-tokens", type=int, default=4096)
    parser.add_argument("--max-tokens", type=int, default=640)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    settings = QwenSettings(
        url=args.qwen_url,
        model=args.model,
        context_tokens=args.context_tokens,
        max_tokens=args.max_tokens,
    )
    if not settings.url:
        parser.error("--qwen-url must be a llama.cpp endpoint")
    print(
        json.dumps(run(args.pairs, args.gold, settings, args.repeats), ensure_ascii=False, indent=2)
    )


if __name__ == "__main__":
    main()
