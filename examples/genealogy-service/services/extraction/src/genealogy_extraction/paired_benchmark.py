"""Run matched Standard/Hybrid experiments through the normal extraction clients."""

import argparse
import hashlib
import json
from collections import Counter
from itertools import product
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

import httpx

from genealogy_extraction.benchmark import evaluate, load_cases, metrics, predictions, unique_span
from genealogy_extraction.compatibility import runtime_implementation_digest
from genealogy_extraction.hybrid import AdaptiveHybridExtractor, HybridReuseSettings
from genealogy_extraction.qwen import (
    QwenClient,
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenSettings,
    QwenUnavailable,
)
from genealogy_extraction.qwen_extraction import PARTIAL_NOTICE, QwenExtractor

GROUPS = {
    "people_occurrences": {"mention"},
    "birth_dates": {"birth_date"},
    "other_dates": {"death_date", "marriage_date", "baptism_date", "burial_date", "document_date"},
    "parents": {"mother", "father", "parent", "child"},
    "marriages": {"spouse"},
    "other_relations": {"adoptive_parent", "adoptive_child", "sibling", "other_kinship"},
    "surname": {"surname"},
    "surname_changes": {"maiden_surname", "married_surname"},
    "geography": {
        "residence",
        "birth_place",
        "origin_place",
        "marriage_place",
        "death_place",
        "baptism_place",
        "burial_place",
    },
}


class CallCapReached(RuntimeError):
    pass


def grouped(per_type):
    return {
        label: metrics(
            *(sum(per_type.get(p, {}).get(k, 0) for p in predicates) for k in ("tp", "fp", "fn"))
        )
        for label, predicates in GROUPS.items()
    }


def replay_transport(path):
    """Fixed synthetic proposals are separate from the reference and never used in live mode."""
    proposals = json.loads(path.read_text(encoding="utf-8"))

    def handle(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "synthetic"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        body = json.loads(request.content)
        payload = json.loads(body["messages"][1]["content"].removesuffix("/no_think").strip())
        fmt = body["response_format"]
        schema = fmt.get("json_schema", fmt)["schema"]
        properties = set(schema["properties"])

        def rows(item):
            return proposals.get("\n".join(item["segments"]).strip(), {"mentions": [], "facts": []})

        if "records" in payload:
            data = {
                "records": [
                    {"record_id": record["record_id"], "mentions": rows(record)["mentions"]}
                    for record in payload["records"]
                ]
            }
        else:
            row = rows(payload)
            if properties == {"mentions"}:
                data = {"mentions": row["mentions"]}
            elif properties == {"facts"}:
                data = {"facts": row["facts"]}
            else:
                data = row.get("review", {"mentions": [], "facts": []})
        return httpx.Response(
            200,
            json={
                "model": "synthetic-replay",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(data)}}],
            },
        )

    return httpx.MockTransport(handle)


def reference_people(case, annotations):
    """Only human-provided occurrence groups define distinct people in a benchmark."""
    request, coverage, expected = case
    if "mention" not in coverage or not annotations:
        return None
    ids = {}
    for index, group in enumerate(annotations):
        if not group:
            raise ValueError("Empty reference person")
        for quote in group:
            span = unique_span(request.text, quote)
            if span in ids:
                raise ValueError("A mention belongs to multiple reference people")
            ids[span] = index
    if ids.keys() != expected["mention"]:
        raise ValueError("Reference people must partition all annotated occurrences")
    return ids


def score_people(case, result, ids):
    if ids is None:
        return None
    actual = predictions(result, case[1], case[2])["mention"] if result else set()
    detected = {ids[span] for span in actual if span in ids}
    return metrics(len(detected), len(actual - ids.keys()), len(set(ids.values()) - detected))


def measure(case, settings, mode, cap, transport, token_cap, people):
    request = case[0]
    calls = Counter()
    models = set()
    contexts = set()
    estimated = False

    def observe(event):
        nonlocal estimated
        if event.get("generation_calls"):
            reserved = calls["reserved"] + event["token_reservation"]
            if calls["generations"] >= cap or (token_cap is not None and reserved > token_cap):
                raise CallCapReached
            calls["reserved"] = reserved
            calls["generations"] += 1
        if event.get("path"):
            calls["http"] += 1
        if event.get("metadata_path"):
            calls["metadata"] += 1
        if event.get("served_model"):
            models.add(event["served_model"])
        if "context_limit" in event:
            contexts.add(event["context_limit"])
            estimated |= event["preflight_estimated"]
        for key in ("prompt_tokens", "completion_tokens"):
            if type(event.get(key)) is int and event[key] >= 0:
                calls[key] += event[key]
                calls[key + "_samples"] += 1

    client = QwenClient(settings, transport=transport, telemetry=observe)
    extractor = (
        QwenExtractor(client)
        if mode == "standard"
        else AdaptiveHybridExtractor(
            client, max_reviews=settings.review_max_calls, reuse=HybridReuseSettings()
        )
    )
    started = perf_counter()
    result = None
    status = "complete"
    try:
        result = extractor.extract(request)
        if any(s.startswith(PARTIAL_NOTICE) for s in result.limitations):
            status = "partial"
    except (CallCapReached, QwenUnavailable, QwenInvalidOutput, QwenContextExceeded) as error:
        status = type(error).__name__
    elapsed = perf_counter() - started
    usage = {
        key: calls[key] if calls[key + "_samples"] == calls["generations"] > 0 else None
        for key in ("prompt_tokens", "completion_tokens")
    }
    diagnostic = result.diagnostics if result else None
    return result, {
        "case": request.page_id,
        "status": status,
        "seconds": elapsed,
        "generation_calls": calls["generations"],
        "http_posts": calls["http"],
        "http_requests": calls["http"] + calls["metadata"],
        "accepted_changes": diagnostic.accepted_changes if diagnostic else None,
        "rejected_changes": diagnostic.rejected_changes if diagnostic else None,
        "review_reasons": diagnostic.reason_counts if diagnostic else {},
        "resolution_reasons": dict(
            sum((Counter(r.resolution_reasons) for r in result.reviews), Counter())
        )
        if result
        else {},
        "reserved_tokens": calls["reserved"] if transport is None else None,
        "people": score_people(case, result, people),
        "review_calls": diagnostic.review_calls if diagnostic else None,
        "termination": diagnostic.termination_counts if diagnostic else {},
        "review_status": dict(Counter(r.status for r in result.reviews)) if result else {},
        "groups": grouped(evaluate([result], [case])["per_type"]),
        "reported_models": sorted(models),
        "context_limits": sorted(contexts),
        "prompt_estimated": estimated,
        **usage,
        "adaptive_mode": getattr(extractor, "selected_mode", None),
        "batches": getattr(extractor, "batch_stats", {}),
    }


def experiment(cases, settings, mode, repeat, cap, transport, *, token_cap=None, people=None):
    results, rows = zip(
        *(
            measure(
                case, settings, mode, cap, transport, token_cap, (people or {}).get(case[0].page_id)
            )
            for case in cases
        ),
        strict=True,
    )
    scores = evaluate(results, cases)
    usage = [row[k] for row in rows for k in ("prompt_tokens", "completion_tokens")]
    return {
        "mode": mode,
        "repeat": repeat,
        "review_cap": settings.review_max_calls,
        "token_cap_per_case": token_cap,
        "people": metrics(*(sum(row["people"][k] for row in rows) for k in ("tp", "fp", "fn")))
        if all(row["people"] is not None for row in rows)
        else None,
        "call_cap_per_case": cap,
        "complete": all(row["status"] == "complete" for row in rows),
        "groups": grouped(scores["per_type"]),
        "per_type": scores["per_type"],
        "generations": sum(r["generation_calls"] for r in rows),
        "http_requests": sum(r["http_requests"] for r in rows),
        "total_tokens": sum(usage) if None not in usage else None,
        "seconds": sum(r["seconds"] for r in rows),
        "cases": rows,
    }


def compare(runs):
    pairs = []
    for left, right in product(runs, repeat=2):
        if (
            left["mode"] != "standard"
            or right["mode"] != "hybrid"
            or left["repeat"] != right["repeat"]
        ):
            continue
        same_budget = all(
            left[k] == right[k] for k in ("review_cap", "call_cap_per_case", "token_cap_per_case")
        )
        same_recall = (
            left["complete"]
            and right["complete"]
            and all(
                (a["people"] or {}).get("recall") == (b["people"] or {}).get("recall")
                for a, b in zip(left["cases"], right["cases"], strict=True)
            )
            and all(
                a["groups"][key]["recall"] == b["groups"][key]["recall"]
                for a, b in zip(left["cases"], right["cases"], strict=True)
                for key in GROUPS
            )
        )
        if same_budget or same_recall:
            pairs.append(
                {
                    "repeat": left["repeat"],
                    "standard_cap": left["review_cap"],
                    "hybrid_cap": right["review_cap"],
                    "same_budget": same_budget,
                    "same_recall": same_recall,
                    "both_complete": left["complete"] and right["complete"],
                    "hybrid_minus_standard_seconds": right["seconds"] - left["seconds"],
                    "hybrid_minus_standard_tokens": right["total_tokens"] - left["total_tokens"]
                    if None not in (left["total_tokens"], right["total_tokens"])
                    else None,
                    "hybrid_minus_standard_calls": right["generations"] - left["generations"],
                }
            )
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--review-caps", nargs="+", type=int, default=[4, 8])
    parser.add_argument("--call-cap", type=int, default=64)
    parser.add_argument(
        "--token-cap", type=int, help="Preflight prompt plus maximum output, per case"
    )
    parser.add_argument("--repeats", type=int, default=1)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--replay", type=Path)
    source.add_argument("--live-settings", type=Path)
    args = parser.parse_args()
    if args.repeats < 1 or args.call_cap < 1 or any(n < 0 or n > 100 for n in args.review_caps):
        parser.error("Invalid experiment limits")
    if args.token_cap is not None and (args.token_cap < 1 or args.replay):
        parser.error("Use a positive token cap with a live tokenizer")
    if args.output.exists() or args.output.is_symlink():
        parser.error("Choose a new output file")
    issues = []
    cases = list(load_cases(args.gold, source_issues=issues))
    if not cases or any(
        item["code"] == "date_not_supported_by_reference_excerpt" for item in issues
    ):
        parser.error("Review gold cases and excluded dates before comparing runs")
    annotations = json.loads(args.gold.read_text(encoding="utf-8"))
    people = {
        case[0].page_id: reference_people(case, row.get("person_groups"))
        for case, row in zip(cases, annotations["cases"], strict=True)
    }
    if args.replay:
        transport = replay_transport(args.replay)
        config = {
            "url": "http://synthetic.invalid",
            "staged_prose": True,
            "review_repair_attempts": 1,
        }
    else:
        config = json.loads(args.live_settings.read_text(encoding="utf-8"))
        transport = None
    settings = QwenSettings.model_validate(config)
    if not settings.url:
        parser.error("Configure the local model URL")
    if args.token_cap is not None and any(
        profile.tokenizer == "estimate"
        or profile.tokenizer == "auto"
        and profile.protocol == "openai"
        for profile in (settings, settings.reviewer_settings())
    ):
        parser.error("A token cap requires a server or local tokenizer for both profiles")
    report = {
        "inference": "synthetic_replay" if args.replay else "live",
        "source_issues": issues,
        "staged_prose": settings.staged_prose,
        "gold_sha256": hashlib.sha256(args.gold.read_bytes()).hexdigest(),
        "implementation_sha256": runtime_implementation_digest(),
        "configuration_sha256": hashlib.sha256(
            (args.replay or args.live_settings).read_bytes()
        ).hexdigest(),
        "extractor": settings.model if not args.replay else "synthetic",
        "reviewer": settings.reviewer_settings().model if not args.replay else "synthetic",
        "runs": [],
    }
    for repeat, cap in product(range(1, args.repeats + 1), dict.fromkeys(args.review_caps)):
        settings = QwenSettings.model_validate({**config, "review_max_calls": cap})
        modes = ["standard", "hybrid"] if repeat % 2 else ["hybrid", "standard"]
        for mode in modes:
            report["runs"].append(
                experiment(
                    cases,
                    settings,
                    mode,
                    repeat,
                    args.call_cap,
                    transport,
                    token_cap=args.token_cap,
                    people=people,
                )
            )
    report["pairs"] = compare(report["runs"])
    with NamedTemporaryFile("w", dir=args.output.parent, delete=False, encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.write("\n")
    Path(file.name).replace(args.output)
    print(
        json.dumps(
            {
                "inference": report["inference"],
                "runs": len(report["runs"]),
                "complete": sum(r["complete"] for r in report["runs"]),
            }
        )
    )
    if any(not r["complete"] for r in report["runs"]):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
