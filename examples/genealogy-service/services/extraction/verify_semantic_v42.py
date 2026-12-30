"""Private regression and dedicated, non-production llama.cpp acceptance."""

import argparse
import ipaddress
import json
import os
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen import QwenSettings, SemanticPool
from genealogy_extraction.semantic_v4 import analyze
from genealogy_extraction.semantic_v41 import catalog
from genealogy_extraction.semantic_v42 import REVIEW
from verify_semantic_v4 import check_nodes, load
from verify_semantic_v41 import run_case, score, simulator, summary, validate


def check_profile(profiles):
    if len(profiles) != 2:
        raise ValueError("Two dedicated nodes required")
    for profile in profiles:
        host = ipaddress.ip_address(urlsplit(profile.url).hostname)
        if not host.is_private or host.is_link_local or host.is_unspecified or host.is_multicast:
            raise ValueError("Expected private IP")
        if (
            profile.protocol != "llama_cpp"
            or profile.context_tokens != 65536
            or profile.model.split("/")[-1] != "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf"
            or profile.json_mode != "schema"
            or profile.max_tokens < 1536
        ):
            raise ValueError("Unexpected model profile")
    check_nodes(profiles)
    with httpx.Client(timeout=5, trust_env=False) as client:
        for profile in profiles:
            props = client.get(profile.url + "/props").raise_for_status().json()
            if props["default_generation_settings"]["n_ctx"] != 65536:
                raise ValueError("Unexpected server context")


def assess(rows, live, private):
    totals = summary(rows)
    measures = totals["all"]
    quality = (
        totals["quality_and_completion_met"]
        and measures["precision"] >= 0.98
        and measures["f1"] >= 0.94
    )
    if not private:
        # Some blind sets contain no marriages or no parents.
        quality = all(
            r["complete"] and not r["quotes_invalid"] and not r["homonym_merges"] for r in rows
        ) and all(
            (measures[k] or 0) >= threshold
            for k, threshold in (("precision", 0.98), ("recall", 0.90), ("f1", 0.94))
        )
    speed = (
        all(r["seconds"] <= (120 if r["chars"] == 4950 else 300) for r in rows) if private else None
    )
    reviewed = all(
        r["replay_ok"]
        and (
            not r["review_diagnostics"].get("candidates") or r["review_diagnostics"].get("checked")
        )
        and (
            not r["review_diagnostics"].get("review_requested")
            or r["review_diagnostics"].get("review_success")
        )
        and not any(
            r["review_diagnostics"].get(k, 0)
            for k in ("unavailable", "generation_uncertain", "context_limit")
        )
        for r in rows
    )
    if private:
        reviewed = (
            reviewed
            and all(r["calls"] > 0 for r in rows)
            and all(
                any(r["node_generation_ms"].get(f"endpoint_{i}_ms", 0) > 0 for r in rows)
                for i in range(2)
            )
        )
    totals.update(
        quality_and_completion_met=quality if live else None,
        performance_met=speed if live else None,
        thresholds_met=(quality and speed is not False and reviewed) if live else None,
    )
    return totals


def read_export(path, filename):
    # No extraction to disk and no user-controlled filesystem paths.
    with tarfile.open(path, "r:gz") as archive:
        (entry,) = [m for m in archive if m.isfile() and Path(m.name).name == filename]
        if entry.size > 64 * 1024 * 1024:
            raise ValueError("Unexpected export size")
        return json.load(archive.extractfile(entry))


def replay_wire(artifact, truncate):
    # The export contains final window selections, not the original HTTP bodies.
    # Map by source and typed occurrence, never by a gold label or a new F index.
    source = artifact.request.text
    records = {r.start: r for r in analyze(source, 6)}
    by_window = {}
    for review in artifact.reviews:
        state = review.semantic_window
        if not state or state.v4_revision != 6:
            raise ValueError("Expected 4.1 window")
        text = source[state.start : state.end]
        if text in by_window:
            raise ValueError("Ambiguous replay window")
        votes = by_window[text] = {}
        for index, row in enumerate(catalog(records[state.start], state.start, state.end)):
            votes[row[:4]] = (
                "confirmed"
                if (state.start, index) in state.v4_selection
                else "rejected"
                if state.v4_counts.get(f"decision_F{index + 1}_rejected")
                else "uncertain"
            )

    def handle(req):
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "offline"})
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 64})
        if req.url.path != "/v1/chat/completions":
            return httpx.Response(404)
        messages = json.loads(req.content)["messages"]
        data = json.loads(messages[-1]["content"].removesuffix("\n/no_think"))
        result = {"confirmed": [], "rejected": [], "uncertain": []}
        primary = REVIEW not in messages[0]["content"]
        if primary:
            # Only the first primary packet does discovery. Subsequent
            # primary batches may contain a cropped section of this window.
            fragment = data["text"]
            old = by_window.get(fragment)
            if old is None:
                (old,) = [rows for text, rows in by_window.items() if fragment in text]
            for fid, row in data["candidates"].items():
                result[old.get(tuple(row[:4]), "uncertain")].append(fid)
        else:
            result["confirmed"] = list(data["candidates"])
        limited = truncate and not primary
        return httpx.Response(
            200,
            json={
                "choices": [
                    dict(
                        finish_reason="length" if limited else "stop",
                        message={"content": "{" if limited else json.dumps(result)},
                    )
                ]
            },
        )

    return httpx.MockTransport(handle)


def replay(private, archive40, archive41, profiles, tmp):
    data40 = read_export(archive40, "extraction.json")
    data41 = read_export(archive41, "analysis.json")["artifacts"]
    for name, inputs in (("4.0", data40), ("4.1", [x["payload"] for x in data41])):
        results = [ExtractionResult.model_validate(x["data"]) for x in inputs]
        matched = []
        for case in private:
            (artifact,) = [r for r in results if r.request.text == case["text"]]
            matched.append(artifact)
        scores = [
            dict(score(r, c), complete=True, performance_target_seconds=None)
            for r, c in zip(matched, private, strict=True)
        ]
        totals = summary(scores)
        print(
            json.dumps(
                dict(
                    baseline=name,
                    all=totals["all"],
                    parents=totals["parent_relations"],
                    spouse=totals["by_type"]["spouse"],
                    bad_quotes=sum(r["quotes_invalid"] for r in scores),
                    homonym_merges=sum(r["homonym_merges"] for r in scores),
                )
            )
        )
    for truncate in (True, False):
        rows = []
        for i, (case, artifact) in enumerate(zip(private, matched, strict=True)):
            pool = SemanticPool(
                database=Path(tmp) / f"replay-{truncate}-{i}.db", endpoints=profiles, retries=0
            )
            cfg = QwenSettings(semantic_version="4.2", semantic_pool=pool, review_max_calls=8)
            rows.append(run_case(case, cfg, replay_wire(artifact, truncate)))
        print(
            json.dumps(
                dict(
                    simulated=True,
                    reviewer="length" if truncate else "confirm",
                    summary=assess(rows, False, True),
                    recovered=sum(
                        r["review_diagnostics"].get("technical_recovered", 0) for r in rows
                    ),
                    bad_quotes=sum(r["quotes_invalid"] for r in rows),
                    homonym_merges=sum(r["homonym_merges"] for r in rows),
                ),
                allow_nan=False,
            )
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--private", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument("--live-profiles", type=Path)
    parser.add_argument("--reservation", type=Path)
    parser.add_argument("--archives", type=Path, nargs=2, metavar=("V40", "V41"))
    args = parser.parse_args()
    if args.archives and not args.simulate:
        parser.error("--archives requires --simulate")
    os.umask(0o077)
    private = load(args.private)
    if (
        sorted(len(c["text"]) for c in private) != [4950, 9855]
        or sum(len(c["facts"]) for c in private) != 248
    ):
        raise ValueError("Incomplete private corpus")
    fixtures = Path(__file__).parent / "tests/fixtures"
    corpora = {
        "private": private,
        "blind": load(fixtures / "v41_blind.json"),
        "events": load(fixtures / "v41_events.json"),
    }
    for cases in corpora.values():
        for case in cases:
            validate(case)
    if args.simulate:
        profiles = [
            dict(
                url=f"http://node-{i}.invalid", model="fake", context_tokens=65536, max_tokens=4096
            )
            for i in range(2)
        ]
        transport = simulator()
    else:
        if not args.reservation:
            raise ValueError("Dedicated endpoint reservation required")
        import fcntl

        lock = args.reservation.open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        profiles = load(args.live_profiles)
        transport = httpx.HTTPTransport(trust_env=False, retries=0)
    passed = True
    with TemporaryDirectory() as tmp:
        if args.archives:
            replay(private, *args.archives, profiles, tmp)
        for name, cases in corpora.items():
            rows = []
            for i, case in enumerate(cases):
                pool = SemanticPool(
                    database=Path(tmp) / f"{name}-{i}.db", endpoints=profiles, deadline_seconds=320
                )
                if not args.simulate:
                    check_profile(pool.endpoints)
                cfg = QwenSettings(semantic_version="4.2", semantic_pool=pool, review_max_calls=8)
                row = run_case(case, cfg, transport)
                rows.append(row)
                print(
                    json.dumps(
                        dict(corpus=name, case=i, simulated=args.simulate, **row), allow_nan=False
                    ),
                    flush=True,
                )
            result = assess(rows, not args.simulate, name == "private")
            print(
                json.dumps(
                    dict(corpus=name, simulated=args.simulate, summary=result), allow_nan=False
                ),
                flush=True,
            )
            passed &= bool(result["thresholds_met"])
    print(
        json.dumps(
            {"acceptance": "not_measured" if args.simulate else "passed" if passed else "failed"}
        )
    )
    return 0 if args.simulate or passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(
            json.dumps({"acceptance": "incomplete", "error": type(exc).__name__}), file=sys.stderr
        )
        sys.exit(2)
