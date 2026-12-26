"""Replay and live, matched-mode acceptance for the two synthetic research documents."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from urllib.parse import urlsplit

import httpx

from genealogy_extraction.benchmark import metrics
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.evidence_values import name_key, temporal_value
from genealogy_extraction.hybrid import AdaptiveHybridExtractor, HybridReuseSettings
from genealogy_extraction.paired_benchmark import CallCapReached
from genealogy_extraction.qwen import (
    QwenClient,
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenSettings,
    QwenUnavailable,
)
from genealogy_extraction.qwen_extraction import PARTIAL_NOTICE, QwenExtractor
from genealogy_extraction.semantic import SemanticExtractor, claim_keys
from genealogy_extraction.semantic_contract import PROMPT, SemanticResponse
from genealogy_extraction.semantic_grounding import forms, place_key
from genealogy_extraction.semantic_wire import recover_payload

# Recorded numeric-model replies were generated with this exact prompt.
LEGACY_PROMPT = """
Проанализируй семейную хронику.

Извлеки всех людей, даты и места рождения,
родительские связи, браки и изменения фамилий.

Ответь компактным JSON следующей структуры:

{
  "people": [[1, "ФИО", "дата рождения", "место рождения"]],
  "parents": [[1, 2]],
  "marriages": [[1, 2, "дата брака"]],
  "surname_changes": [[1, "новая фамилия"]]
}

Даты записывай в формате YYYY-MM-DD.
Неизвестные значения обозначай null.
Учитывай контекст, местоимения и падежи.
Не объединяй разных людей с одинаковыми именами.
Первое поле people — уникальный положительный целочисленный ID человека.
В parents: ID ребёнка, ID родителя; в marriages: два ID супругов и дата;
в surname_changes: ID человека и новая фамилия.
Ссылайся только на ID из people. Различай полных тёзок разными ID.
Не выдумывай отсутствующие сведения.
Не добавляй пояснений вне JSON.

Исходный текст:

"""


CATEGORIES = (
    "people",
    "birth_dates",
    "birth_places",
    "parents",
    "marriages",
    "marriage_dates",
    "surname_changes",
)
FACTS = dict(
    birth_date="birth_dates",
    birth_place="birth_places",
    parent="parents",
    father="parents",
    mother="parents",
    child="parents",
    spouse="marriages",
    marriage_date="marriage_dates",
    married_surname="surname_changes",
)


@dataclass
class Rows:
    people: dict = field(default_factory=dict)
    facts: list = field(default_factory=list)

    def numeric(self, answer, namespace):
        for code, name, *_ in answer.people:
            self.people[namespace, code] = name
        for code, predicate, other, value in claim_keys(answer):
            self.facts.append(
                (predicate, (namespace, code), (namespace, other) if other else None, value)
            )

    def projected(self, result):
        self.people.update({m.id: m.name.value or m.original_text for m in result.mentions})
        for fact in result.facts:
            other = next(
                (
                    code
                    for code in fact.depends_on_ids
                    if code not in {fact.subject_id, result.request.input_version_id}
                ),
                None,
            )
            self.facts.append((fact.predicate, fact.subject_id, other, fact.value.value))

    def standard(self, answer, request, namespace):
        sources = request["messages"][-1]["content"].removesuffix("/no_think").strip()
        try:
            source = json.loads(sources)
        except ValueError:
            source = {}
        payloads = [answer, *answer.get("records", [])]
        for index, row in enumerate(payloads):
            if not isinstance(row, dict):
                continue
            prefix = (namespace, index)
            for i, mention in enumerate(row.get("mentions", [])):
                if isinstance(mention, dict) and isinstance(mention.get("name"), str):
                    code = mention.get("id")
                    wire_id = code if isinstance(code, str) else i
                    self.people[prefix, wire_id] = mention["name"]
            anchors = source.get("verified_mention_anchors", []) if isinstance(source, dict) else []
            for anchor in anchors:
                self.people.setdefault((prefix, anchor["id"]), anchor["name"])
            for fact in row.get("facts", []):
                if not isinstance(fact, dict) or fact.get("predicate") not in FACTS:
                    continue
                code, target = fact.get("subject"), fact.get("related")
                if isinstance(code, str) and (target is None or isinstance(target, str)):
                    self.facts.append(
                        (
                            fact["predicate"],
                            (prefix, code),
                            (prefix, target) if target else None,
                            fact.get("value") if isinstance(fact.get("value"), str) else None,
                        )
                    )


def name_agrees(source, expected):
    return len(source.split()) == len(expected.split()) and all(
        name_key(actual) in forms(nominal)
        for actual, nominal in zip(source.split(), expected.split(), strict=True)
    )


def facts_by_type(rows):
    for predicate, code, target, value in rows:
        category = FACTS.get(predicate)
        if category is None:
            continue
        if category in {"birth_dates", "marriage_dates"} and value:
            normalized = temporal_value(value)
            value = normalized.value if normalized else value
        elif category == "birth_places" and value:
            value = place_key(value)
        elif category == "surname_changes" and value:
            value = name_key(value)
        if predicate == "child":
            code, target = target, code
        yield category, code, target, value


def score(rows, gold):
    known = list(enumerate(gold["people"], 1))
    by_type = list(facts_by_type(rows.facts))
    dates = defaultdict(set)
    places = defaultdict(set)
    for category, code, _, value in by_type:
        if category == "birth_dates":
            dates[code].add(value)
        if category == "birth_places":
            places[code].add(value)
    resolved = {}
    unmatched = ambiguous = 0
    for code, name in rows.people.items():
        options = [(i, date, place) for i, (n, date, place) in known if name_agrees(name, n)]
        if len(options) > 1:
            options = [
                (i, date, place)
                for i, date, place in options
                if (date is not None and date in dates[code])
                or (place is not None and place_key(place) in places[code])
            ]
            if len(options) != 1:
                ambiguous += 1
                continue
        if len(options) == 1:
            resolved[code] = options[0][0]
        else:
            unmatched += 1

    actual = defaultdict(set)
    actual["people"] = {(i,) for i in resolved.values()}
    unresolved = Counter(people=unmatched + ambiguous)
    for category, code, target, value in by_type:
        person, other = resolved.get(code), resolved.get(target)
        if person is None or (
            category in {"parents", "marriages", "marriage_dates"} and other is None
        ):
            unresolved[category] += 1
            continue
        if category == "parents":
            actual[category].add((person, other))
        elif category in {"marriages", "marriage_dates"}:
            pair = tuple(sorted((person, other)))
            actual[category].add(pair if category == "marriages" else (*pair, value))
        else:
            actual[category].add((person, value))
    expected = {
        "people": {(i,) for i, _ in known},
        "birth_dates": {(i, row[1]) for i, row in known if row[1]},
        "birth_places": {(i, place_key(row[2])) for i, row in known if row[2]},
        "parents": {tuple(row) for row in gold["parents"]},
        "marriages": {tuple(sorted(row[:2])) for row in gold["marriages"]},
        "marriage_dates": {(*sorted(row[:2]), row[2]) for row in gold["marriages"] if row[2]},
        "surname_changes": {(code, name_key(value)) for code, value in gold["surname_changes"]},
    }
    return {
        "categories": {
            key: metrics(
                len(actual[key] & target),
                len(actual[key] - target) + unresolved[key],
                len(target - actual[key]),
            )
            for key, target in expected.items()
        },
        "identity": {
            "resolved_mentions": len(resolved),
            "distinct_people": len(actual["people"]),
            "unmatched_mentions": unmatched,
            "ambiguous_mentions": ambiguous,
            "repeated_mentions": len(resolved) - len(actual["people"]),
        },
        "unresolved": {key: unresolved[key] for key in CATEGORIES},
    }


def evidence(result):
    if result is None:
        return None
    spans = {s.entity_id: s for s in result.spans}
    valid = sum(
        all(
            ref.quote == result.request.text[spans[f.id].start : spans[f.id].end]
            for ref in f.source_refs
        )
        for f in result.facts
    )
    diagnostics = result.diagnostics
    return {
        "exact_fact_spans": valid,
        "proposed_facts": len(result.facts),
        "unsupported_claims": diagnostics.reason_counts if diagnostics else {},
        "covered_source_chars": diagnostics.semantic_covered_chars if diagnostics else None,
        "total_source_chars": len(result.request.text),
    }


class ObservedClient(QwenClient):
    """Observe raw completions in memory; the report contains only aggregates."""

    def __init__(self, settings, rows, counts, **kwargs):
        self.rows, self.counts = rows, counts
        self.sequence = 0
        super().__init__(settings, **kwargs)

    def _post(self, client, path, data, cancelled=None):
        response = super()._post(client, path, data, cancelled)
        if path != "/v1/chat/completions":
            return response
        self.sequence += 1
        try:
            content = response["choices"][0]["message"]["content"]
            if data["messages"][0]["content"].startswith(PROMPT):
                answer = json.loads(content)
                try:
                    canonical = SemanticResponse.model_validate(answer, strict=True)
                except ValueError:
                    recovered = recover_payload(answer, "")
                    if recovered is None:
                        raise ValueError("Invalid recorded response") from None
                    canonical, legacy_errors, identity_errors = recovered
                    if legacy_errors or identity_errors:
                        self.counts["unscorable_raw_replies"] += 1
                self.rows.numeric(canonical, self.sequence)
            else:
                answer = json.loads(content)
                if isinstance(answer, dict):
                    self.rows.standard(answer, data, self.sequence)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            self.counts["unscorable_raw_replies"] += 1
        return response


def replay_transport(case):
    def handle(request):
        body = json.loads(request.content)
        if request.url.path == "/apply-template":
            prompt = body["messages"][0]["content"]
            if prompt != PROMPT + case["gold"]["text"]:
                raise ValueError("Semantic replay source differs from the experimental request")
            # Verify the original recorded prompt, not a fabricated new-model reply.
            digest = hashlib.sha256((LEGACY_PROMPT + case["gold"]["text"]).encode()).hexdigest()
            if digest != case["prompt_sha256"]:
                raise ValueError("Semantic replay prompt differs from the experimental request")
            return httpx.Response(200, json={"prompt": "recorded prompt"})
        if request.url.path == "/tokenize":
            return httpx.Response(
                200, json={"tokens": [0] * case["reply"]["usage"]["prompt_tokens"]}
            )
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(200, json=case["reply"])
        raise ValueError("Unexpected replay endpoint")

    return httpx.MockTransport(handle)


def score_graph(result, gold):
    """Use the production adapter and direct relationship graph, with gold only for scoring."""
    from genealogy_matching.graph import GraphInput, build_graph
    from genealogy_matching.graph.adapters import from_proposal
    from genealogy_matching.relationships import context_from_extraction, infer_relationships

    graph_rows = Rows()
    adapter_rows = Rows()
    evidence_count = proposed_count = bound = unlinked = 0
    truncated = False
    graph_nodes = unresolved_nodes = 0
    if result is not None:
        context = context_from_extraction(result)
        dataset = context.dataset
        inference = infer_relationships(context)
        truncated = inference.truncated
        graph = build_graph(
            GraphInput(
                datasets=(dataset,),
                relations=tuple(
                    from_proposal(proposal, revision_id=f"{proposal.id}:replay")
                    for proposal in inference.proposals
                ),
                source_revision=dataset.inputs[0].sha256,
            )
        )
        graph_nodes = len(graph.nodes)
        unresolved_nodes = sum(
            node.identity_kind == "unresolved_mention" and len(node.mention_ids) == 1
            for node in graph.nodes
        )
        endpoints = {
            node.key: node.mention_ids[0] for node in graph.nodes if len(node.mention_ids) == 1
        }
        for rows in (graph_rows, adapter_rows):
            rows.people.update({m.id: m.name.value or m.original_text for m in dataset.mentions})
            rows.facts.extend(
                (f.predicate, f.subject_id, None, f.value.value)
                for f in dataset.facts
                if f.predicate in {"birth_date", "birth_place"}
            )
        relations = {"parent", "father", "mother", "child", "spouse"}
        for fact in dataset.facts:
            if fact.predicate not in relations:
                continue
            bound += int(fact.related_mention_id is not None)
            unlinked += int(fact.related_mention_id is None)
            adapter_rows.facts.append(
                (fact.predicate, fact.subject_id, fact.related_mention_id, None)
            )
        texts = {v.id: v.text for v in dataset.inputs}
        for item in graph.projection():
            a, b = endpoints.get(item.source), endpoints.get(item.target)
            kind = item.relationship.kind
            if kind == "parent":
                graph_rows.facts.append(("parent", b, a, None))
            elif kind == "spouse":
                graph_rows.facts.append(("spouse", a, b, None))
                if date := item.relationship.date.value:
                    graph_rows.facts.append(("marriage_date", a, b, date))
            else:
                continue
            proposed_count += int(
                all(assertion.status == "proposed" for assertion in item.assertions)
            )
            evidence_count += int(
                any(
                    ref.start is not None
                    and ref.end is not None
                    and ref.quote == texts[ref.input_version_id][ref.start : ref.end]
                    and {a, b} <= set(ref.mention_ids)
                    and bool(ref.fact_ids)
                    for assertion in item.assertions
                    for ref in assertion.source_refs
                )
            )
    predicates = ("parents", "marriages", "marriage_dates")
    graph = score(graph_rows, gold)
    adapter = score(adapter_rows, gold)
    return {
        "graph": {p: graph["categories"][p] for p in predicates},
        "adapter": {p: adapter["categories"][p] for p in predicates[:2]},
        "identities": graph["identity"],
        "adapter_linked": bound,
        "adapter_unlinked": unlinked,
        "proposed": proposed_count,
        "graph_nodes": graph_nodes,
        "distinct_unresolved_nodes": unresolved_nodes,
        "truncated": truncated,
        "exact_relationship_evidence": evidence_count,
    }


def run_case(
    key, case, mode, settings, *, transport=None, max_calls=32, token_cap=50000, timeout=3600
):
    raw = Rows()
    counts = Counter()
    served = set()
    started = perf_counter()

    def observe(event):
        if event.get("generation_calls"):
            reserved = counts["reserved_tokens"] + event["token_reservation"]
            if (
                counts["generation_calls"] >= max_calls
                or reserved > token_cap
                or perf_counter() - started > timeout
            ):
                raise CallCapReached()
            counts["reserved_tokens"] = reserved
            counts["generation_calls"] += 1
        if event.get("served_model"):
            served.add(Path(event["served_model"]).name)
        for name in ("prompt_tokens", "completion_tokens", "generation_seconds"):
            value = event.get(name)
            if type(value) in (int, float) and value >= 0:
                counts[name] += value
                counts[name + "_samples"] += 1

    client = ObservedClient(settings, raw, counts, transport=transport, telemetry=observe)
    provider = {
        "standard": QwenExtractor,
        "hybrid": partial(
            AdaptiveHybridExtractor,
            max_reviews=settings.review_max_calls,
            reuse=HybridReuseSettings(),
        ),
        "semantic": SemanticExtractor,
    }[mode](client)
    request = ExtractionRequest(
        source_id="acceptance",
        document_id=key,
        page_id=key,
        input_version_id=f"{key}-v1",
        document_type="other",
        text=case["gold"]["text"],
    )
    result = None
    status = "complete"
    try:
        result = ExtractionResult.model_validate_json(provider.extract(request).model_dump_json())
        if any(s.startswith(PARTIAL_NOTICE) for s in result.limitations):
            status = "partial"
    except (CallCapReached, QwenUnavailable, QwenInvalidOutput, QwenContextExceeded) as error:
        status = type(error).__name__
    graph = score_graph(result, case["gold"])
    elapsed = perf_counter() - started
    projected = Rows()
    if result:
        projected.projected(result)
    diagnostics = result.diagnostics if result else None
    return {
        "status": status,
        "seconds": elapsed,
        "models": sorted(served),
        "generated": counts["generation_calls"],
        "reserved_tokens": counts["reserved_tokens"],
        "usage": {
            name: counts[name]
            if counts[name + "_samples"] == counts["generation_calls"] > 0
            else None
            for name in ("prompt_tokens", "completion_tokens", "generation_seconds")
        },
        "unscorable_raw_replies": counts["unscorable_raw_replies"],
        "raw": score(raw, case["gold"]),
        "final": score(projected, case["gold"]),
        "genealogy": graph,
        "evidence": evidence(result),
        "review": {
            "calls": diagnostics.review_calls,
            "accepted": diagnostics.accepted_changes,
            "rejected": diagnostics.rejected_changes,
        }
        if diagnostics
        else None,
    }


def accepted(run, *, performance=False):
    genealogy = run["genealogy"]
    categories = (
        *run["final"]["categories"].values(),
        *genealogy["adapter"].values(),
        *genealogy["graph"].values(),
    )
    graph_edges = sum(genealogy["graph"][kind]["tp"] for kind in ("parents", "marriages"))
    functional = (
        run["status"] == "complete"
        and all(row["fp"] == row["fn"] == 0 for row in categories)
        and run["final"]["identity"]["repeated_mentions"] == 0
        and genealogy["identities"]["ambiguous_mentions"] == 0
        and genealogy["identities"]["repeated_mentions"] == 0
        and genealogy["graph_nodes"]
        == genealogy["distinct_unresolved_nodes"]
        == genealogy["identities"]["distinct_people"]
        and not genealogy["truncated"]
        and genealogy["adapter_unlinked"] == 0
        and genealogy["adapter_linked"]
        == genealogy["proposed"]
        == genealogy["exact_relationship_evidence"]
        == graph_edges
        and run["evidence"]["exact_fact_spans"] == run["evidence"]["proposed_facts"]
    )
    if not performance:
        return functional
    usage = run["usage"]
    return (
        functional
        and 1 <= run["generated"] <= 3
        and (run["review"] is not None and run["generated"] - run["review"]["calls"] == 1)
        and all(usage[key] is not None for key in ("prompt_tokens", "completion_tokens"))
        and usage["prompt_tokens"] + usage["completion_tokens"] <= 5000
        and run["seconds"] <= 300
    )


def write_report(destination, report):
    destination = destination.resolve()
    body = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=destination.parent, delete=False
    ) as file:
        temporary = Path(file.name)
        file.write(body)
    try:
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--cases", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--endpoint", default="http://127.0.0.1:8080")
    parser.add_argument("--model")
    parser.add_argument("--model-revision")
    parser.add_argument("--expected-served-model", default="Qwen3.8-27B-UD-IQ3_XXS.gguf")
    parser.add_argument("--reviewer-model")
    parser.add_argument("--context-tokens", type=int, default=4096)
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument("--max-calls", type=int, default=32)
    parser.add_argument("--token-cap", type=int, default=50000)
    parser.add_argument("--timeout-seconds", type=float, default=3600)
    args = parser.parse_args()
    if args.execute and (
        not args.model
        or not args.model_revision
        or urlsplit(args.endpoint).hostname not in {"localhost", "127.0.0.1", "::1"}
    ):
        parser.error("Live acceptance requires a loopback endpoint, model alias and revision")
    if min(args.max_calls, args.token_cap, args.timeout_seconds) <= 0:
        parser.error("Call, token and time caps must be positive")
    if args.cases.resolve() == args.output.resolve():
        parser.error("Output must differ from the cases file")
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    if not cases or (args.execute and not {"chronicle", "control"} <= cases.keys()):
        parser.error("Live acceptance requires both research cases")
    settings = QwenSettings(
        url=args.endpoint,
        model=args.model or "archive-replay",
        max_tokens=args.max_tokens,
        context_tokens=args.context_tokens,
        timeout_seconds=300,
        review_max_calls=8,
        review_repair_attempts=1,
        staged_prose=True,
        disable_qwen_thinking=True,
        normalize_inflected_names=True,
        reviewer={
            "model": args.reviewer_model,
            "max_tokens": args.max_tokens,
            "context_tokens": args.context_tokens,
            "timeout_seconds": 300,
            "disable_qwen_thinking": True,
        }
        if args.reviewer_model
        else None,
    )
    profiles = ("standard", "hybrid", "semantic") if args.execute else ("semantic",)
    runs = {
        mode: {
            case_id: run_case(
                case_id,
                case,
                mode,
                settings,
                transport=replay_transport(case) if args.replay else None,
                max_calls=args.max_calls,
                token_cap=args.token_cap,
                timeout=args.timeout_seconds,
            )
            for case_id, case in cases.items()
        }
        for mode in profiles
    }
    served_as_expected = (
        all(args.expected_served_model in run["models"] for run in runs["semantic"].values())
        if args.execute
        else None
    )
    passed = served_as_expected is not False and all(
        accepted(run, performance=args.execute and case_id == "chronicle")
        for case_id, run in runs["semantic"].items()
    )
    write_report(
        args.output,
        {
            "source": "live" if args.execute else "historical_wire_replay",
            "model_revision": args.model_revision,
            "expected_served_model": args.expected_served_model if args.execute else None,
            "served_as_expected": served_as_expected,
            "budgets": {
                "context_tokens": args.context_tokens,
                "max_tokens": args.max_tokens,
                "max_calls": args.max_calls,
                "token_reservation_cap": args.token_cap,
                "case_time_before_attempt_seconds": args.timeout_seconds,
                "review_calls": {"semantic": 2, "standard": 8, "hybrid": 8},
            },
            "runs": runs,
            "semantic_functional_acceptance": passed if args.execute else None,
            "semantic_replay_passed": passed if args.replay else None,
        },
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
