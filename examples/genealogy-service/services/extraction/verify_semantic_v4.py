"""Private two-endpoint acceptance. Print only aggregate, source-free JSON."""

import argparse
import hashlib
import json
import re
import statistics
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx
from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_benchmark import score_graph
from genealogy_extraction.semantic_resume import ContinueSemantic, SemanticExhausted
from genealogy_extraction.semantic_v4 import CONTRACT, analyze, identity_plan
from verify_semantic_v337 import PrivateLedger


def emit(**row):
    print(json.dumps(row, sort_keys=True, allow_nan=False), flush=True)


def load(path):
    if not path.is_file():
        raise FileNotFoundError()
    return json.loads(path.read_bytes().decode("utf-8-sig"))


def sha(source):
    return hashlib.sha256(source.encode()).hexdigest()


def check_nodes(profiles):
    with httpx.Client(timeout=4, trust_env=False, follow_redirects=False) as client:
        for host in profiles:
            url = urlsplit(host.url)
            if (
                url.scheme not in {"https", "http"}
                or url.username
                or url.password
                or url.query
                or url.fragment
                or not url.hostname
                or host.temperature != 0
            ):
                raise ValueError("Invalid host")
            model = client.get(host.url.rstrip("/") + "/v1/models").raise_for_status().json()
            if host.model not in {row["id"] for row in model["data"]}:
                raise ValueError("Different model")
            slots = client.get(host.url.rstrip("/") + "/slots").raise_for_status().json()
            if not slots or any(slot.get("is_processing") is not False for slot in slots):
                raise RuntimeError("Busy")


def evaluate(result, gold, *, unique=False):
    # Independent mention alignment: the human key is an exact original span.
    labels = {
        (start, end): pid for pid, ranges in gold["mentions"].items() for start, end in ranges
    }
    if len(labels) != sum(map(len, gold["mentions"].values())):
        raise ValueError("Duplicate gold anchor")
    spans = {s.entity_id: (s.start, s.end) for s in result.spans}
    bound = {m.id: labels.get(spans[m.id], f"U{i}") for i, m in enumerate(result.mentions)}
    actual = Counter()
    evidence = Counter()
    citations = 0
    mismatches = []
    for f in result.facts:
        start, end = spans[f.id]
        if not any(r.quote == result.request.text[start:end] for r in f.source_refs):
            citations += 1
        left = bound[f.subject_id]
        other = [bound[key] for key in f.depends_on_ids if key in bound and key != f.subject_id]
        right = other[0] if other else None
        if f.predicate in {"spouse", "marriage_date", "divorce", "divorce_date"} and right:
            left, right = sorted((left, right))
        key = (
            f.predicate,
            left,
            right,
            None
            if f.predicate
            in {"parent", "biological_parent", "adoptive_parent", "spouse", "divorce"}
            else f.value.value,
        )
        actual[key] += 1
        evidence[(*key, start, end)] += 1
    if unique:
        actual = Counter(actual.keys())
    scores = {}
    expected = Counter(tuple(item) for item in gold["facts"])
    for kind in sorted(set(gold["categories"])):
        predicted = Counter({k: v for k, v in actual.items() if k[0] == kind})
        reference = Counter({k: v for k, v in expected.items() if k[0] == kind})
        if kind in {"parent", "biological_parent", "adoptive_parent", "spouse"}:
            predicted = Counter(predicted.keys())
            reference = Counter(reference.keys())
        tp = sum((predicted & reference).values())
        fp = sum((predicted - reference).values())
        fn = sum((reference - predicted).values())
        scores[kind] = dict(
            tp=tp,
            fp=fp,
            fn=fn,
            precision=tp / (tp + fp) if tp + fp else None,
            recall=tp / (tp + fn) if tp + fn else None,
            f1=2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
        )
        for tag, delta in [("fp", predicted - reference), ("fn", reference - predicted)]:
            for claim in delta.elements():
                mismatches.append([tag, kind, *claim[1:3], sha(str(claim[-1]))[:12]])
    graph = None
    if graph_gold := gold.get("graph"):
        graph = score_graph(result, dict(graph_gold, text=result.request.text))["graph"]
        graph = {
            k: {m: row.get(m) for m in ("tp", "fp", "fn", "precision", "recall", "f1")}
            for k, row in graph.items()
        }
    exact_sources = Counter(tuple(item) for item in gold.get("evidence", []))
    source_quality = None
    if "evidence" in gold:
        source_quality = dict(
            tp=sum((evidence & exact_sources).values()),
            fp=sum((evidence - exact_sources).values()),
            fn=sum((exact_sources - evidence).values()),
        )
    # Compare independently labelled per-occurrence spans, including negative assertions.
    revisions = {
        review.semantic_window.v4_revision
        for review in result.reviews
        if review.semantic_window and review.semantic_window.version == "5"
    }
    if len(revisions) > 1:
        raise ValueError("Mixed Semantic V4 revisions")
    records = (
        analyze(result.request.text, revisions.pop()) if revisions else analyze(result.request.text)
    )
    projected = {}
    groupings = identity_plan(result.request.text, records)
    for review in result.reviews:
        state = review.semantic_window
        if not state or state.version != "5":
            continue
        for rec in records:
            for mention in rec.mentions:
                if state.start <= mention.start < mention.end <= state.end:
                    projected[(mention.start, mention.end)] = groupings[mention.ref]
    clusters = {}
    for bounds, key in labels.items():
        if bounds in projected:
            clusters.setdefault(projected[bounds], set()).add(key)
    collisions = sum(len(keys) > 1 for keys in clusters.values())
    constraints = None
    if "constraints" in gold:
        neutral = {"different", "unknown", "no_parent", "no_marriage"}
        refs = {
            m.ref: labels.get((m.start, m.end), f"U{m.ref}")
            for rec in records
            for m in rec.mentions
        }
        observed = Counter(
            (kind, refs[a], refs[b], lo, hi)
            for rec in records
            for kind, a, b, lo, hi in rec.constraints
        )
        expected_constraints = Counter(tuple(row) for row in gold["constraints"])
        if any(
            len(row) != 5
            or row[0] not in neutral
            or row[1] not in labels.values()
            or row[2] not in labels.values()
            for row in expected_constraints
        ):
            raise ValueError("Invalid negative evidence label")
        constraints = dict(
            tp=sum((observed & expected_constraints).values()),
            fp=sum((observed - expected_constraints).values()),
            fn=sum((expected_constraints - observed).values()),
            fp_rows=list((observed - expected_constraints).elements()),
            fn_rows=list((expected_constraints - observed).elements()),
        )
    return dict(
        by_type=scores,
        graph=graph,
        evidence=source_quality,
        homonym_merges=collisions,
        constraints=constraints,
        bad_quotes=citations,
        discrepancies=mismatches,
        **({"matched": list((expected & actual).keys())} if unique else {}),
    )


def meets_relation_thresholds(scores):
    """Check graph edges and their independently anchored mention IDs."""
    for category, kind in (("parents", "parent"), ("marriages", "spouse")):
        for value in (scores["graph"].get(category), scores["by_type"].get(kind)):
            if value is None:
                return False
            if value["recall"] is None:
                if value["fp"]:
                    return False
            elif (
                (value["precision"] or 0) < 0.99
                or value["recall"] < 0.95
                or (value["f1"] or 0) < 0.97
            ):
                return False
    return True


def transport(mode, answers):
    if mode == "live":
        return None

    def handle(req):
        if req.url.path == "/slots":
            return httpx.Response(200, json=[{"is_processing": False}])
        if req.url.path == "/apply-template":
            return httpx.Response(
                200, json={"prompt": json.loads(req.content)["messages"][0]["content"]}
            )
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [0] * max(1, len(req.content) // 3)})
        if req.url.path != "/v1/chat/completions":
            return httpx.Response(404)
        item = json.loads(req.content)
        key = sha(item["messages"][0]["content"])
        if mode == "replay":
            if key not in answers:
                return httpx.Response(422)
            return httpx.Response(200, json=answers[key])
        return httpx.Response(
            200,
            json={
                "model": item["model"],
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps({"rows": []})},
                    }
                ],
            },
        )

    return httpx.MockTransport(handle)


def one(request, settings, ledger, wire, annotation):
    from genealogy_matching.graph import GraphInput, build_graph
    from genealogy_matching.graph.adapters import from_proposal
    from genealogy_matching.relationships import context_from_extraction, infer_relationships

    if settings.semantic_version == "3.3.6":
        from genealogy_extraction.v336.semantic import SemanticExtractor as Frozen

        engine = Frozen
    else:
        engine = SemanticExtractor
    started = time.monotonic()
    before = ledger.report()
    first_cycle = ledger.cycle
    previous = None
    stalled = 0
    while True:
        if ledger.seconds_left() <= 0:
            raise TimeoutError("Acceptance deadline")
        if ledger.cycle - first_cycle >= ledger.config.max_cycles:
            raise SemanticExhausted("cycles")
        ledger.cycle += 1
        provider = engine(QwenClient(settings, transport=wire))
        provider.semantic_store = ledger
        try:
            result = provider.extract(request)
            break
        except ContinueSemantic:
            progress = ledger.report()
            marker = (
                progress["completed"],
                progress["total"],
                progress["covered"],
                progress["facts"],
            )
            stalled = stalled + 1 if previous == marker else 0
            if stalled >= ledger.config.max_stalled_cycles:
                raise SemanticExhausted("stalls") from None
            previous = marker
    after = ledger.report()
    totals = Counter(after["metrics"])
    totals.subtract(before["metrics"])
    context = context_from_extraction(result)
    proposals = infer_relationships(context)
    graph = build_graph(
        GraphInput(
            datasets=(context.dataset,),
            relations=tuple(
                from_proposal(item, revision_id=f"{item.id}:acceptance")
                for item in proposals.proposals
            ),
            source_revision=context.dataset.inputs[0].sha256,
        )
    )
    elapsed = time.monotonic() - started
    d = result.diagnostics
    stats = d.semantic_stages
    measures = evaluate(result, annotation) if annotation else None
    attempts = d.semantic_attempts or []
    occupancy = []
    for i, trace in enumerate(attempts):
        durations = trace.get("durations", {})
        occupancy.append(
            dict(
                order=i,
                endpoint=trace.get("endpoint"),
                execution=durations.get("/v1/chat/completions", durations.get("generation")),
                admission=trace.get("preflight_seconds", durations.get("admission")),
                completion=trace.get("completion_tokens"),
                outcome=trace.get("outcome"),
            )
        )
    return dict(
        seconds=elapsed,
        source_wait_seconds=d.semantic_stages.get("scheduler", {}).get("wait_seconds"),
        occupancy=occupancy,
        reasons=d.reason_counts,
        graph_nodes=len(graph.nodes),
        verified=stats.get("coverage", {}).get("verified_chars"),
        covered=d.semantic_covered_chars,
        review=stats.get("coverage", {}).get("needs_review"),
        cycles=ledger.cycle - first_cycle,
        calls=totals["generation_calls"],
        reserved_calls=after["reserved_calls"] - before["reserved_calls"],
        prompt_tokens=totals["prompt_tokens"] if d.total_prompt_tokens is not None else None,
        completion_tokens=totals["completion_tokens"]
        if d.total_completion_tokens is not None
        else None,
        model_claims=stats.get("model_claims", {}),
        cpu_claims=stats.get("cpu_claims", {}),
        published=dict(Counter(f.predicate for f in result.facts)),
        graph_edges=dict(Counter(edge.relationship.kind for edge in graph.projection())),
        identity=stats.get("document_identity", {}),
        projection_digest=sha(
            json.dumps(
                {
                    "spans": sorted((s.entity_id, s.start, s.end) for s in result.spans),
                    "mentions": {m.id: m.model_dump(mode="json") for m in result.mentions},
                    "facts": {f.id: f.model_dump(mode="json") for f in result.facts},
                    "edges": sorted(
                        (e.relationship.kind, e.source, e.target) for e in graph.projection()
                    ),
                },
                sort_keys=True,
            )
        ),
        phases=stats.get("v4", {}),
        nodes={k: v for k, v in stats.items() if k.startswith("endpoint_")},
        limits=d.termination_counts,
        scores=measures,
        plan_complete=all(r.status == "completed" for r in result.reviews)
        and d.semantic_covered_chars == len(request.text)
        and not proposals.truncated,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sha", required=True)
    parser.add_argument("--mode", choices=("simulate", "replay", "live"), default="simulate")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--profiles", type=Path)
    parser.add_argument("--deadline", type=float, default=300)
    parser.add_argument("--max-calls", type=int, default=34)
    parser.add_argument("--max-tokens", type=int, default=500000)
    parser.add_argument("--reservation", type=Path)
    parser.add_argument("--version", choices=["3.3.6", "3.3.8", "4.0"], default="4.0")
    args = parser.parse_args()
    head = (
        subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, check=True, timeout=10, shell=False
        )
        .stdout.decode()
        .strip()
    )
    if (
        args.sha != head
        or subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            check=True,
            timeout=10,
            shell=False,
        ).stdout
    ):
        raise ValueError("Source mismatch")
    manifest = load(args.manifest)
    if args.mode == "live" and not all(case.get("gold") for case in manifest["cases"]):
        return 3
    if not manifest["cases"]:
        return 3
    if args.mode == "live":
        import fcntl

        if not args.reservation or not args.profiles:
            return 3
        lock = args.reservation.open("r+")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        profiles = load(args.profiles)
    else:
        profiles = [dict(url=f"http://fixture-{i}.invalid", model="simulated") for i in range(2)]
    if len(profiles) != 2:
        raise ValueError("Two endpoints required")
    with TemporaryDirectory() as folder:
        pool = SemanticPool(
            endpoints=profiles,
            database=Path(folder) / "admission.db",
            deadline_seconds=args.deadline,
            max_calls=args.max_calls,
            max_tokens=args.max_tokens,
        )
        settings = QwenSettings(
            semantic_version=args.version, semantic_pool=pool, review_max_calls=0
        )
        if args.mode == "live":
            check_nodes(pool.endpoints)
        quality = True
        missing = False
        for index, case in enumerate(manifest["cases"]):
            raw = load(args.manifest.parent / case["input"])
            source = raw["text"]
            if sha(source) != case["sha256"]:
                raise ValueError("Input changed")
            request = ExtractionRequest.model_validate(raw)
            if args.mode == "live" and not case.get("gold"):
                return 3
            gold = load(args.manifest.parent / case["gold"]) if case.get("gold") else None
            if gold:
                trusted = {
                    "parent",
                    "biological_parent",
                    "adoptive_parent",
                    "spouse",
                    "birth_date",
                    "death_date",
                    "birth_place",
                    "death_place",
                    "marriage_date",
                    "divorce",
                    "divorce_date",
                    "married_surname",
                }
                if not set(gold["categories"]) <= trusted or any(
                    not re.fullmatch("P[0-9]{1,6}", x) for x in gold["mentions"]
                ):
                    raise ValueError("Invalid annotation labels")
            if gold and any(
                any(ref is not None and ref not in gold["mentions"] for ref in fact[1:3])
                or fact[0] not in trusted
                or len(fact) != 4
                for fact in gold["facts"]
            ):
                raise ValueError("Invalid annotation endpoints")
            if gold and gold["sha256"] != case["sha256"]:
                raise ValueError("Invalid gold")
            answers = load(args.manifest.parent / case["answers"]) if args.mode == "replay" else {}
            wire = transport(args.mode, answers)
            wall = []
            for trial in range(3 if args.mode == "live" else 1):
                trial_pool = pool.model_copy(
                    update={"database": Path(folder) / f"case-{index}-trial-{trial}.db"}
                )
                trial_settings = settings.model_copy(update={"semantic_pool": trial_pool})
                ledger = PrivateLedger(trial_pool, time.monotonic() + trial_pool.deadline_seconds)
                if args.mode == "live":
                    check_nodes(pool.endpoints)
                row = one(request, trial_settings, ledger, wire, gold)
                wall.append(row["seconds"])
                emit(
                    case=index,
                    trial=trial,
                    sha=head,
                    mode=args.mode,
                    contract=CONTRACT if args.version == "4.0" else args.version,
                    source_hash=case["sha256"],
                    chars=len(source),
                    cold=trial == 0,
                    profiles=[
                        dict(
                            model=profile.model,
                            temperature=profile.temperature,
                            context_tokens=profile.context_tokens,
                            max_tokens=profile.max_tokens,
                        )
                        for profile in pool.endpoints
                    ],
                    **row,
                )
                if (
                    args.mode == "live"
                    and row["calls"]
                    and (row["prompt_tokens"] is None or row["completion_tokens"] is None)
                ):
                    missing = True
                if not row["plan_complete"]:
                    return 1
                if not gold or not row["scores"]["graph"] or row["scores"]["evidence"] is None:
                    missing = True
                elif not {"parent", "spouse"} <= set(gold["categories"]):
                    missing = True
                elif row["scores"]["homonym_merges"] or row["scores"]["evidence"]["fp"]:
                    quality = False
                if args.mode == "live" and gold and "constraints" not in gold:
                    missing = True
                if gold and row["scores"]["constraints"]:
                    quality &= (
                        not row["scores"]["constraints"]["fp"]
                        and not row["scores"]["constraints"]["fn"]
                    )
                if not gold or not row["scores"]["graph"]:
                    missing = True
                else:
                    quality &= row["scores"]["bad_quotes"] == 0
                    if not {"parents", "marriages"} <= row["scores"]["graph"].keys():
                        missing = True
                    quality &= meets_relation_thresholds(row["scores"])
                    quality &= not any(
                        item[1] not in {"parent", "spouse"}
                        for item in row["scores"]["discrepancies"]
                    )
                ledger.deadline = time.monotonic() + pool.deadline_seconds
                restored = one(request, trial_settings, ledger, wire, gold)
                emit(
                    case=index,
                    trial=trial,
                    mode="cache",
                    seconds=restored["seconds"],
                    calls=restored["calls"],
                )
                if (
                    restored["calls"]
                    or restored["reserved_calls"]
                    or any(
                        row[k] != restored[k]
                        for k in (
                            "scores",
                            "projection_digest",
                            "graph_edges",
                            "published",
                            "verified",
                            "covered",
                            "review",
                        )
                    )
                ):
                    return 1
            median = statistics.median(wall)
            emit(case=index, median=median, maximum=max(wall), runs=len(wall), mode=args.mode)
            if args.mode == "live" and len(source) in {5183, 10672}:
                quality &= median <= {5183: 120, 10672: 180}[len(source)]
                if len(source) == 5183 and gold:
                    if Counter(k for k, *_ in gold["facts"] if k in {"parent", "spouse"}) != dict(
                        parent=52, spouse=12
                    ):
                        missing = True
                elif len(source) == 10672 and gold:
                    if (
                        len(gold["facts"]) != 205
                        or sum(k in {"parent", "spouse"} for k, *_ in gold["facts"]) != 101
                    ):
                        missing = True
            if case.get("deadline") and args.mode == "live" and median > case["deadline"]:
                quality = False
    return 3 if missing else 0 if quality else 2


if __name__ == "__main__":
    try:
        exit_code = main()
    except SemanticExhausted as exc:
        emit(status="budget", reason=exc.reason)
        exit_code = 1
    except FileNotFoundError:
        emit(status="missing")
        exit_code = 3
    except Exception as exc:
        emit(status="error", error_type=type(exc).__name__)
        exit_code = 1
    sys.exit(exit_code)
