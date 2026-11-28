"""Measure one provider in a fresh process against explicitly reviewed assertions."""

import argparse
import hashlib
import json
import platform
import statistics
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.experimental_result import GLiNERExtractionResult
from genealogy_extraction.gliner25 import PERSON_RELATIONS
from genealogy_extraction.providers import create_extractor

SYMMETRIC = {"spouse", "sibling"}


def relation_key(predicate, subject, targets, precision):
    endpoints = (subject, *targets)
    return (tuple(sorted(endpoints)) if predicate in SYMMETRIC else endpoints, precision)


def unique_span(text, quote):
    start = text.index(quote)
    if not quote or text.find(quote, start + 1) != -1:
        raise ValueError(f"Gold quote must identify one occurrence: {quote!r}")
    return start, start + len(quote)


def load_cases(path):
    corpus = json.loads(path.read_text(encoding="utf-8"))
    if corpus["review"] != "manual_source_review" or not corpus["cases"]:
        raise ValueError("A manually reviewed set of source excerpts is required")
    ids = set()
    for case in corpus["cases"]:
        case_id = case["id"]
        if case_id in ids:
            raise ValueError(f"Repeated case ID {case_id}")
        ids.add(case_id)
        request = ExtractionRequest(
            text=case["text"],
            source_id="kozlovka",
            document_id="kozlovka-docx",
            page_id=case_id,
            input_version_id="gold-" + hashlib.sha256(case["text"].encode()).hexdigest()[:16],
            document_type=case["document_type"],
        )
        coverage = frozenset(case["coverage"])
        expected = defaultdict(set)
        for quote in case.get("mentions", []):
            expected["mention"].add(unique_span(request.text, quote))
        for row in case.get("facts", []):
            predicate, subject, value, precision = row
            subject = unique_span(request.text, subject)
            if predicate in PERSON_RELATIONS:
                target = unique_span(request.text, value)
                expected[predicate].add(relation_key(predicate, subject, [target], precision))
            else:
                expected[predicate].add((subject, value, precision))
        for kind, quote in case.get("evidence", []):
            expected[f"source:{kind}"].add(unique_span(request.text, quote))
        if not coverage or not expected.keys() <= coverage:
            raise ValueError(f"Invalid annotation scope for {case_id}")
        yield request, coverage, expected


def predictions(result, coverage):
    spans = {span.entity_id: (span.start, span.end) for span in result.spans}
    mentions = {mention.id for mention in result.mentions}
    actual = defaultdict(set)
    if "mention" in coverage:
        actual["mention"] = {spans[mid] for mid in mentions}
    for fact in result.facts:
        if fact.predicate not in coverage:
            continue
        subject = spans[fact.subject_id]
        if fact.predicate in PERSON_RELATIONS:
            other = (mentions & set(fact.depends_on_ids)) - {fact.subject_id}
            targets = sorted(spans[mid] for mid in other)
            actual[fact.predicate].add(
                relation_key(fact.predicate, subject, targets, fact.value.precision)
            )
        else:
            actual[fact.predicate].add((subject, fact.value.value, fact.value.precision))
    if isinstance(result, GLiNERExtractionResult):
        for item in result.evidence:
            kind = f"source:{item.kind}"
            if kind in coverage:
                actual[kind].add((item.start, item.end))
    return actual


def metrics(tp, fp, fn):
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
    }


def evaluate(results, cases):
    counts = defaultdict(lambda: [0, 0, 0])
    errors = []
    for result, (request, coverage, expected) in zip(results, cases, strict=True):
        actual = predictions(result, coverage)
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
        "micro": metrics(*map(sum, zip(*counts.values(), strict=True))),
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


def run(provider, gold, repeats):
    cases = list(load_cases(gold))
    start = perf_counter()
    extractor = create_extractor(provider)
    initialization = perf_counter() - start
    boundary = extractor.model if provider == "gliner25" else None
    device = boundary.device if boundary else "cpu"
    cuda = boundary.torch.cuda if boundary and device.startswith("cuda:") else None
    # Include initialization allocations in the peak and release async work before timing.
    if cuda:
        cuda.synchronize(device)
    started = perf_counter()
    extractor.extract(cases[0][0])
    if cuda:
        cuda.synchronize(device)
    warmup = perf_counter() - started
    if boundary and boundary.device != device:
        raise RuntimeError("Device changed during warmup. Rerun explicitly on CPU or strict CUDA.")

    samples, results = [], []
    for _ in range(repeats):
        results = []
        for request, _, _ in cases:
            started = perf_counter()
            results.append(extractor.extract(request))
            if cuda:
                cuda.synchronize(device)
            samples.append(perf_counter() - started)
        if boundary and boundary.device != device:
            raise RuntimeError("Device changed during measurement. Rerun with one device.")

    packages = ["natasha", "yargy", "pymorphy3", "dateparser"]
    if boundary:
        packages.extend(
            ["torch", "gliner2", "transformers", "huggingface-hub", "peft", "safetensors"]
        )
    return {
        "provider": provider,
        "device": device,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "versions": {name: version(name) for name in packages},
        "settings": (extractor.settings.model_dump(exclude={"checkpoint_dir"}) if boundary else {}),
        "fallback_reason": boundary.fallback_reason if boundary else None,
        "gold_sha256": hashlib.sha256(gold.read_bytes()).hexdigest(),
        "cases": len(cases),
        "repeats": repeats,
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
        "quality": evaluate(results, cases),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("natasha", "gliner25"), required=True)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    print(json.dumps(run(args.provider, args.gold, args.repeats), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
