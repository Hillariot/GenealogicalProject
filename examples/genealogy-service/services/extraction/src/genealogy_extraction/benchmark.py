"""Measure one provider in a fresh process against explicitly reviewed assertions."""

import argparse
import hashlib
import json
import platform
import re
import statistics
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from genealogy_extraction.benchmark_audit import stage_errors, telemetry_summary
from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.evidence_values import (
    name_key,
    name_spans,
    source_view,
    temporal_evidence,
    temporal_matches,
    temporal_value,
)
from genealogy_extraction.experimental_result import GLiNERExtractionResult
from genealogy_extraction.providers import create_extractor
from genealogy_extraction.qwen import (
    QwenClient,
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenSettings,
    QwenUnavailable,
)
from genealogy_extraction.qwen_evidence import NAME_FIELDS, RELATIONS, ROLE_WORDS
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.reference_source import numbered_paragraphs

SYMMETRIC = {"spouse", "sibling"}
EVENT_PREDICATES = {"birth_date", "baptism_date", "marriage_date", "death_date", "record_role"}


def relation_key(predicate, subject, targets, precision):
    endpoints = (subject, *targets)
    return (tuple(sorted(endpoints)) if predicate in SYMMETRIC else endpoints, precision)


def unique_span(text, quote):
    if isinstance(quote, list) and len(quote) == 2:
        value, start = quote
        if not value or type(start) is not int or start < 0 or not text.startswith(value, start):
            raise ValueError("Invalid source occurrence in reference")
        return start, start + len(value)
    start = text.index(quote)
    if not quote or text.find(quote, start + 1) != -1:
        raise ValueError(f"Gold quote must identify one occurrence: {quote!r}")
    return start, start + len(quote)


def load_cases(path, *, source_docx=None, source_issues=None):
    corpus = json.loads(path.read_text(encoding="utf-8"))
    if corpus["review"] != "manual_source_review" or not corpus["cases"]:
        raise ValueError("A manually reviewed set of source excerpts is required")
    numbered = numbered_paragraphs(source_docx, corpus["source_sha256"]) if source_docx else set()
    ids = set()
    for case in corpus["cases"]:
        case_id = case["id"]
        if case_id in ids:
            raise ValueError(f"Repeated case ID {case_id}")
        ids.add(case_id)
        request = ExtractionRequest(
            text=case["text"],
            source_id=corpus.get("source_id", "kozlovka"),
            document_id=case.get("document_id", "kozlovka-docx"),
            page_id=case_id,
            input_version_id="gold-" + hashlib.sha256(case["text"].encode()).hexdigest()[:16],
            document_type=case["document_type"],
        )
        coverage = set(case["coverage"])
        expected = defaultdict(set)
        source_dates = [value for _, _, value in temporal_evidence(request.text)]
        excluded = set()
        flags = []
        if paragraphs := sorted(numbered.intersection(case.get("paragraphs", ()))):
            flags.append({"code": "docx_numbering_review", "paragraphs": paragraphs})
        if any(value.precision == "unknown" and "-го " in value.original for value in source_dates):
            flags.append({"code": "source_date_missing_month"})
        for quote in case.get("mentions", []):
            expected["mention"].add(unique_span(request.text, quote))
        for row in case.get("facts", []):
            predicate, subject, value, precision = row
            subject = unique_span(request.text, subject)
            if predicate in RELATIONS:
                target = unique_span(request.text, value)
                expected[predicate].add(relation_key(predicate, subject, [target], precision))
            else:
                if predicate.endswith("_date") and not any(
                    source.precision == precision
                    and (
                        source.value == value
                        or (value is not None and temporal_matches(source, value))
                    )
                    for source in source_dates
                ):
                    excluded.add(predicate)
                if predicate in NAME_FIELDS and value is not None:
                    value = name_key(value)
                expected[predicate].add((subject, value, precision))
        for kind, quote in case.get("evidence", []):
            expected[f"source:{kind}"].add(unique_span(request.text, quote))
        if not coverage or not expected.keys() <= coverage:
            raise ValueError(f"Invalid annotation scope for {case_id}")
        if source_issues is not None:
            source_issues.extend({"case": case_id, **flag} for flag in flags)
            source_issues.extend(
                {
                    "case": case_id,
                    "code": "date_not_supported_by_reference_excerpt",
                    "predicate": predicate,
                    "excluded_values": len(expected[predicate]),
                }
                for predicate in sorted(excluded)
            )
        for predicate in excluded:
            expected.pop(predicate, None)
        coverage.difference_update(excluded)
        if coverage:
            yield request, frozenset(coverage), expected


def occurrences(text, actual, expected):
    """Map supported mentions to the same source occurrence, preferring exact spans."""
    pairs = {item: item for item in actual & expected}
    remaining = {value for value in expected if value not in pairs}
    candidates = defaultdict(set)
    for span in actual - pairs.keys():
        for anchor in remaining:
            outer, inner = sorted((span, anchor), key=lambda s: s[1] - s[0], reverse=True)
            a, b = outer
            c, d = inner
            if a <= c < d <= b and (c - a, d - a) in name_spans(text[a:b], text[c:d]):
                candidates[span].add(anchor)
    counts = defaultdict(int)
    for targets in candidates.values():
        for target in targets:
            counts[target] += 1
    for span, targets in candidates.items():
        if len(targets) == 1:
            anchor = next(iter(targets))
            if counts[anchor] == 1:
                pairs[span] = anchor
    return pairs


def expected_mentions(expected):
    spans = set(expected.get("mention", ()))
    for predicate, items in expected.items():
        if predicate in RELATIONS:
            for endpoints, _ in items:
                spans.update(endpoints)
        elif predicate != "mention" and not predicate.startswith("source:"):
            spans.update(row[0] for row in items)
    return spans


def grounded_value(fact, mention):
    predicate, value = fact.predicate, fact.value
    quote = fact.source_refs[0].quote
    if predicate in NAME_FIELDS:
        raw = value.original or value.value
        if (
            raw
            and value.value
            and name_key(raw) == name_key(value.value)
            and list(name_spans(mention.original_text, raw))
            and list(name_spans(quote, raw))
        ):
            return name_key(value.value)
        return ("unsupported", value.value)
    if predicate.endswith("_date"):
        for _, _, temporal in temporal_evidence(quote):
            if temporal.precision != value.precision:
                continue
            if (
                value.value is not None
                and temporal_matches(temporal, value.value)
                and (value.original is None or temporal_matches(temporal, value.original))
            ):
                return temporal.value
            if (
                value.value is None
                and (value.earliest, value.latest) == (temporal.earliest, temporal.latest)
                and value.original == temporal.original
            ):
                return None
        return ("unsupported", value.value)
    return value.value


def predictions(result, coverage, expected):
    spans = {span.entity_id: (span.start, span.end) for span in result.spans}
    mentions = {mention.id: mention for mention in result.mentions}
    mapped = occurrences(
        result.request.text, {spans[mid] for mid in mentions}, expected_mentions(expected)
    )
    actual = defaultdict(set)
    if "mention" in coverage:
        actual["mention"] = {mapped.get(spans[mid], spans[mid]) for mid in mentions}
    for fact in result.facts:
        if fact.predicate not in coverage:
            continue
        subject = mapped.get(spans[fact.subject_id], spans[fact.subject_id])
        if fact.predicate in RELATIONS:
            other = (mentions.keys() & set(fact.depends_on_ids)) - {fact.subject_id}
            low, high = spans[fact.id]
            targets = sorted(
                mapped.get(spans[mid], spans[mid])
                for mid in other
                if low <= spans[mid][0] < spans[mid][1] <= high
            )
            actual[fact.predicate].add(
                relation_key(fact.predicate, subject, targets, fact.value.precision)
            )
        else:
            actual[fact.predicate].add(
                (
                    subject,
                    grounded_value(fact, mentions[fact.subject_id]),
                    fact.value.precision,
                )
            )
    if isinstance(result, GLiNERExtractionResult):
        for item in result.evidence:
            kind = f"source:{item.kind}"
            if kind in coverage:
                actual[kind].add((item.start, item.end))
    return actual


def raw_predictions(request, coverage, expected, attempts, *, require_quote=False):
    """Score model content without the verifier, preserving unrelated proposals as errors."""
    actual = defaultdict(set)
    for unit, response, repair, _error, _projection in attempts:
        if repair or response is None:
            continue
        aliases = {}
        for mention in response.mentions:
            candidates = [
                (start + low, start + high)
                for start, end in unit.ranges
                for low, high in name_spans(request.text[start:end], mention.name)
            ]
            located = [
                span
                for span in candidates
                if mention.quote in request.text
                and any(
                    request.text.startswith(mention.quote, offset)
                    and offset <= span[0] < span[1] <= offset + len(mention.quote)
                    for offset in range(max(0, span[1] - len(mention.quote)), span[0] + 1)
                )
            ]
            choices = located if require_quote else (located or candidates)
            aliases[mention.id] = (
                choices[0]
                if len(choices) == 1
                else ("unbound", unit.ranges[0][0], mention.id, mention.name)
            )
        resolved = {anchor for anchor in aliases.values() if len(anchor) == 2}
        mapped = occurrences(request.text, resolved, expected_mentions(expected))
        aliases = {mid: mapped.get(span, span) for mid, span in aliases.items()}
        if "mention" in coverage:
            actual["mention"].update(
                span for span in aliases.values() if len(span) == 2 or not require_quote
            )
        for fact in response.facts:
            predicate = fact.predicate
            if predicate not in coverage:
                continue
            subject = aliases.get(fact.subject, ("unbound_subject", fact.subject))
            if require_quote and (
                not isinstance(subject[0], int)
                or not any(fact.quote in request.text[start:end] for start, end in unit.ranges)
            ):
                continue
            if predicate in RELATIONS:
                target = aliases.get(fact.related, ("unbound_target", fact.related))
                if require_quote and (
                    not isinstance(target[0], int)
                    or not list(name_spans(fact.quote, request.text[target[0] : target[1]]))
                ):
                    continue
                endpoints = (
                    tuple(sorted((subject, target), key=repr))
                    if predicate in SYMMETRIC
                    else (subject, target)
                )
                # When both endpoints are real offsets, use the same canonical key as verified facts.
                if all(len(span) == 2 and isinstance(span[0], int) for span in endpoints):
                    actual[predicate].add(relation_key(predicate, subject, [target], "exact"))
                else:
                    actual[predicate].add((endpoints, "exact"))
                continue
            value, precision = fact.value, "exact"
            if predicate.endswith("_date") or predicate in {"age", "age_previous"}:
                age = not predicate.endswith("_date")
                from_quote = next(
                    (
                        item
                        for _, _, item in temporal_evidence(fact.quote, age=age)
                        if temporal_matches(item, value, age=age)
                    ),
                    None,
                )
                if require_quote and not from_quote:
                    continue
                resolved_value = from_quote or temporal_value(value, age=age)
                if resolved_value:
                    value, precision = resolved_value.value, resolved_value.precision
            elif predicate in NAME_FIELDS:
                value = name_key(value)
            elif predicate == "record_role":
                value = next(
                    (
                        role
                        for role, pattern in ROLE_WORDS.items()
                        if re.fullmatch(pattern, source_view(value))
                    ),
                    value,
                )
            actual[predicate].add((subject, value, precision))
    return actual


def first_verified_predictions(request, coverage, expected, attempts):
    mentions = {}
    facts = {}
    for _unit, _response, repair, _error, projection in attempts:
        if not repair:
            mentions.update(projection.mentions)
            facts.update(projection.facts)
    result = SimpleNamespace(
        request=request,
        mentions=[mention for mention, _ in mentions.values()],
        facts=[fact for fact, _ in facts.values()],
        spans=[span for _, span in (*mentions.values(), *facts.values())],
    )
    return predictions(result, coverage, expected)


def reference_summary(cases, issues):
    counts = Counter()
    for _request, _scope, expected in cases:
        counts.update({key: len(values) for key, values in expected.items()})
    reasons = Counter()
    for issue in issues:
        reasons[issue["code"]] += issue.get("excluded_values", 0)
    return {
        "cases": len(cases),
        "verified_reference_values": counts.total(),
        "reference_values_by_type": dict(sorted(counts.items())),
        "excluded_reference_values": reasons.total(),
        "excluded_by_reason": dict(sorted(reasons.items())),
        "source_issues": issues,
    }


def metrics(tp, fp, fn):
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
    }


def evaluate(results, cases, *, raw=None):
    counts = defaultdict(lambda: [0, 0, 0])
    errors = []
    for index, (result, (request, coverage, expected)) in enumerate(
        zip(results, cases, strict=True)
    ):
        if result is not None and result.request.text != request.text:
            raise ValueError(f"Prediction text differs from the reviewed excerpt {request.page_id}")
        if raw is not None:
            actual = raw_predictions(request, coverage, expected, raw[index])
        else:
            actual = predictions(result, coverage, expected) if result else defaultdict(set)
        for group in sorted(coverage):
            correct = actual[group] & expected[group]
            extra, missing = actual[group] - expected[group], expected[group] - actual[group]
            for i, items in enumerate((correct, extra, missing)):
                counts[group][i] += len(items)
            if extra or missing:
                errors.append(
                    {
                        "case": request.page_id,
                        "type": group,
                        "extra": sorted(extra, key=repr),
                        "missing": sorted(missing, key=repr),
                    }
                )
    return {
        "micro": metrics(*(map(sum, zip(*counts.values(), strict=True)) if counts else (0, 0, 0))),
        "per_type": {group: metrics(*counts[group]) for group in sorted(counts)},
        "errors": errors,
    }


def peak_ram_bytes():
    if platform.system() == "Windows":
        try:
            import psutil
        except ImportError:
            return None
        return getattr(psutil.Process().memory_info(), "peak_wset", None)
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if platform.system() == "Darwin" else peak * 1024


def run(provider, gold, repeats, *, qwen_settings=None, source_docx=None):
    source_issues = []
    cases = list(load_cases(gold, source_docx=source_docx, source_issues=source_issues))
    if not cases:
        raise ValueError("No reviewed cases left after checking their sources")
    telemetry = []
    attempts = []
    start = perf_counter()
    if provider == "qwen":
        if qwen_settings is None or not qwen_settings.url:
            raise ValueError("An explicit llama.cpp endpoint is required for the Qwen benchmark")
        extractor = QwenExtractor(
            QwenClient(qwen_settings, telemetry=telemetry.append),
            observe=lambda *event: attempts.append(event),
        )
    else:
        extractor = create_extractor(provider)
    initialization = perf_counter() - start
    boundary = extractor.model if provider == "gliner25" else None
    device = boundary.device if boundary else ("llama.cpp" if provider == "qwen" else "cpu")
    cuda = boundary.torch.cuda if boundary and device.startswith("cuda:") else None
    # Include initialization allocations in the peak and release async work before timing.
    if cuda:
        cuda.synchronize(device)
    started = perf_counter()
    try:
        extractor.extract(cases[0][0])
    except (QwenInvalidOutput, QwenContextExceeded):
        pass
    if cuda:
        cuda.synchronize(device)
    warmup = perf_counter() - started
    telemetry.clear()
    if boundary and boundary.device != device:
        raise RuntimeError("Device changed during warmup. Rerun explicitly on CPU or strict CUDA.")

    samples, results, raw = [], [], []
    failures = Counter()
    for _ in range(repeats):
        results, raw = [], []
        for request, _, _ in cases:
            started = perf_counter()
            attempts.clear()
            try:
                results.append(extractor.extract(request))
            except (QwenInvalidOutput, QwenContextExceeded, QwenUnavailable) as exc:
                failures[type(exc).__name__] += 1
                results.append(None)
            raw.append(tuple(attempts))
            if cuda:
                cuda.synchronize(device)
            samples.append(perf_counter() - started)
        if boundary and boundary.device != device:
            raise RuntimeError("Device changed during measurement. Rerun with one device.")

    packages = (
        ["httpx", "pydantic"]
        if provider == "qwen"
        else ["natasha", "yargy", "pymorphy3", "dateparser"]
    )
    if boundary:
        packages.extend(
            ["torch", "gliner2", "transformers", "huggingface-hub", "peft", "safetensors"]
        )
    quality = evaluate(results, cases)
    event_cases = [
        (request, coverage & EVENT_PREDICATES, expected) for request, coverage, expected in cases
    ]
    reference = reference_summary(cases, source_issues)
    excluded = reference["excluded_reference_values"]
    micro = quality["micro"]
    audit = Counter()
    review = []
    if provider == "qwen":
        for result, events, (request, coverage, expected) in zip(results, raw, cases, strict=True):
            initial = raw_predictions(request, coverage, expected, events)
            final = predictions(result, coverage, expected) if result else defaultdict(set)
            scoped = {key: expected[key] for key in coverage}
            first = first_verified_predictions(request, coverage, expected, events)
            audit.update(stage_errors(initial, first, final, scoped))
            source_candidates = raw_predictions(
                request, coverage, expected, events, require_quote=True
            )
            for key, gold_values in scoped.items():
                rejected = (gold_values & source_candidates[key]) - first[key]
                audit["candidate_false_rejections_with_literal_source"] += len(rejected)
                if rejected:
                    review.append(
                        {
                            "case": request.page_id,
                            "predicate": key,
                            "values": sorted(rejected, key=repr),
                            "initial_diagnostics": [
                                issue
                                for _, _, repair, _, projection in events
                                if not repair
                                for issue in projection.issues
                            ],
                        }
                    )
            audit["invalid_initial_responses"] += sum(
                error is not None and not repair for _, _, repair, error, _ in events
            )
    return {
        "provider": provider,
        "device": device,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "versions": {name: version(name) for name in packages},
        "settings": (
            qwen_settings.model_dump(exclude={"url"})
            if provider == "qwen"
            else extractor.settings.model_dump(exclude={"checkpoint_dir"})
            if boundary
            else {}
        ),
        **reference,
        "sensitivity_with_excluded_as_missing": metrics(
            micro["tp"], micro["fp"], micro["fn"] + excluded
        ),
        "request_failures": dict(failures),
        "qwen_requests": telemetry_summary(telemetry) if provider == "qwen" else None,
        "raw_model_quality": evaluate(results, cases, raw=raw) if provider == "qwen" else None,
        "model_and_verifier_errors": dict(audit) if provider == "qwen" else None,
        "candidate_false_rejection_review": review,
        "fallback_reason": boundary.fallback_reason if boundary else None,
        "gold_sha256": hashlib.sha256(gold.read_bytes()).hexdigest(),
        "cases": len(cases),
        "repeats": repeats,
        "quality_scope": "last_repeat",
        "init_seconds": initialization,
        "warmup_seconds": warmup,
        "median_seconds_per_fragment": statistics.median(samples),
        "p95_seconds_per_fragment": statistics.quantiles(samples, n=100, method="inclusive")[94]
        if len(samples) > 1
        else samples[0],
        "characters_per_second": repeats * sum(len(case[0].text) for case in cases) / sum(samples),
        "peak_process_ram_bytes": peak_ram_bytes(),
        "cuda_build": boundary.torch.version.cuda if boundary else None,
        "cuda_device_name": cuda.get_device_name(device) if cuda else None,
        "cuda_capability": cuda.get_device_capability(device) if cuda else None,
        "cuda_arches": cuda.get_arch_list() if cuda else None,
        "peak_vram_allocated_bytes": cuda.max_memory_allocated(device) if cuda else None,
        "peak_vram_reserved_bytes": cuda.max_memory_reserved(device) if cuda else None,
        "quality": quality,
        "event_quality": evaluate(results, event_cases),
        "raw_event_quality": evaluate(results, event_cases, raw=raw)
        if provider == "qwen"
        else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("natasha", "gliner25", "qwen"), required=True)
    parser.add_argument("--qwen-url")
    parser.add_argument("--source-docx", type=Path)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--audit-only", action="store_true")
    parser.add_argument("--model", default="qwen3-8b")
    parser.add_argument("--context-tokens", type=int, default=4096)
    parser.add_argument("--max-tokens", type=int, default=1536)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.audit_only:
        issues = []
        cases = list(load_cases(args.gold, source_docx=args.source_docx, source_issues=issues))
        print(json.dumps(reference_summary(cases, issues), indent=2, ensure_ascii=False))
        return
    settings = (
        QwenSettings(
            url=args.qwen_url,
            model=args.model,
            context_tokens=args.context_tokens,
            max_tokens=args.max_tokens,
        )
        if args.provider == "qwen"
        else None
    )
    if settings and not settings.url:
        parser.error("--provider qwen requires --qwen-url")
    report = run(
        args.provider,
        args.gold,
        args.repeats,
        qwen_settings=settings,
        source_docx=args.source_docx,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
