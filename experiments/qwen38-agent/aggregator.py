import argparse
import hashlib
import json
import unicodedata
from collections import Counter
from pathlib import Path

BASE = Path.home() / "istoki-qwen38-agent"
FIELDS = ("people", "dates", "events", "relationships")


def normalize(value):
    value = unicodedata.normalize("NFKC", value)
    return " ".join(value.casefold().split())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()

    raw = args.source.read_bytes()

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251")

    files = sorted(args.cache.glob("chunk_*.json"))

    if not files:
        raise SystemExit("Кеш пуст")

    facts = {}
    rejected = []
    counts = Counter()

    covered = 0
    elapsed = 0
    gaps = []

    for index, path in enumerate(files, 1):
        report = json.loads(
            path.read_text(encoding="utf-8")
        )

        start = report["start"]
        end = report["end"]

        if report["chunk"] != index:
            raise RuntimeError(
                f"Нарушена последовательность: {path.name}"
            )

        if not 0 <= start < end <= len(text):
            raise RuntimeError(
                f"Некорректные границы: {path.name}"
            )

        if report["source_text"] != text[start:end]:
            raise RuntimeError(
                f"Кеш не соответствует источнику: {path.name}"
            )

        if start > covered:
            gaps.append([covered, start])

        covered = max(covered, end)
        elapsed += report.get("elapsed", 0)

        for item in report.get("rejected", []):
            rejected.append({
                **item,
                "chunk": index,
                "reason": "citation_not_found"
            })

        for fact in report.get("verified", []):
            category = fact["category"]
            value = fact["value"]
            evidence = fact["evidence"]
            pos = fact["source_offset"]
            evidence_end = pos + len(evidence)

            if (
                category not in FIELDS
                or not evidence.strip()
                or not start <= pos < evidence_end <= end
                or text[pos:evidence_end] != evidence
            ):
                rejected.append({
                    **fact,
                    "chunk": index,
                    "reason": "aggregation_validation_failed"
                })
                continue

            counts[category] += 1

            key = (
                category,
                normalize(value),
                pos,
                evidence_end
            )

            if key not in facts:
                facts[key] = {
                    "value": value,
                    "category": category,
                    "evidence": evidence,
                    "source_start": pos,
                    "source_end": evidence_end,
                    "chunks": [index]
                }
            elif index not in facts[key]["chunks"]:
                facts[key]["chunks"].append(index)

    if covered < len(text):
        gaps.append([covered, len(text)])

    result = {field: [] for field in FIELDS}

    for fact in sorted(
        facts.values(),
        key=lambda f: f["source_start"]
    ):
        result[fact["category"]].append(fact)

    complete = not gaps and covered == len(text)

    statistics = {
        "source_characters": len(text),
        "chunks": len(files),
        "complete": complete,
        "gaps": gaps,
        "facts_before_deduplication": sum(counts.values()),
        "facts_after_deduplication": len(facts),
        "duplicates_removed": sum(counts.values()) - len(facts),
        "rejected": len(rejected),
        "extraction_seconds": round(elapsed, 2),
        "counts": {
            field: len(result[field])
            for field in FIELDS
        }
    }

    output = {
        "source": args.source.name,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "cache": args.cache.name,
        "statistics": statistics,
        "extraction": result,
        "rejected": rejected
    }

    target = BASE / "results" / args.cache.name
    target.mkdir(parents=True, exist_ok=True)

    destination = target / "extraction.json"
    temporary = destination.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    temporary.replace(destination)

    print("========== СТАТИСТИКА ==========")
    print(json.dumps(statistics, ensure_ascii=False, indent=2))

    print("\n========== ЛЮДИ ==========")
    for person in result["people"]:
        print(person["value"], "|", person["evidence"])

    print("\n========== ДАТЫ ==========")
    for date in result["dates"]:
        print(date["value"], "|", date["evidence"])

    print("\n========== РЕЗУЛЬТАТ ==========")
    print(destination)

    if not complete:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
