import argparse
import hashlib
import json
import re
from pathlib import Path

from agent import BASE, save_json
from aggregator import normalize

FIELDS = ("people", "dates", "events", "relationships")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def spans(text, value, ignore_case=False):
    flags = re.IGNORECASE if ignore_case else 0
    return [
        (m.start(), m.end())
        for m in re.finditer(re.escape(value), text, flags)
    ]



def find_person(value, evidence):
    canonical = re.sub(
        r"^(?:тов\.|т\.)\s+",
        "",
        value.strip()
    )

    pattern = (
        r"(?<!\w)"
        + re.escape(canonical)
        + r"(?!\w)"
    )

    matches = list(re.finditer(
        pattern, evidence, re.IGNORECASE
    ))

    if not matches and re.fullmatch(
        r"[А-ЯЁа-яё]+(?:ов|ев|ёв|ин|ын)",
        canonical,
        re.IGNORECASE
    ):
        pattern = (
            r"(?<!\w)"
            + re.escape(canonical)
            + r"(?:а|у|ым|ом|е)(?!\w)"
        )

        matches = list(re.finditer(
            pattern, evidence, re.IGNORECASE
        ))

    return canonical, matches


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("extractor", type=Path)
    parser.add_argument("reviewer", type=Path)
    args = parser.parse_args()

    raw = args.source.read_bytes()

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251")

    primary = sorted(args.extractor.glob("chunk_*.json"))
    secondary = sorted(args.reviewer.glob("chunk_*.json"))

    if not primary or not secondary:
        raise RuntimeError("Отсутствуют результаты проходов")

    if [p.name for p in primary] != [p.name for p in secondary]:
        raise RuntimeError("Наборы фрагментов не совпадают")

    merged = {}
    uncertain = []
    rejected = []
    covered = 0
    elapsed = {"extractor": 0, "reviewer": 0}

    for index, (first, second) in enumerate(
        zip(primary, secondary), 1
    ):
        a = load(first)
        b = load(second)

        if a["model"] != b["model"]:
            raise RuntimeError("Модели проходов отличаются")

        for report in (a, b):
            start = report["start"]
            end = report["end"]

            if report["chunk"] != index:
                raise RuntimeError("Нарушена нумерация")

            if not 0 <= start < end <= len(text):
                raise RuntimeError("Некорректные границы")

            if report["source_text"] != text[start:end]:
                raise RuntimeError("Источник не совпадает")

        if (a["start"], a["end"]) != (b["start"], b["end"]):
            raise RuntimeError("Границы проходов отличаются")

        if a["start"] > covered:
            raise RuntimeError("Обнаружен пропуск текста")

        covered = max(covered, a["end"])

        for stage, report in (
            ("extractor", a),
            ("reviewer", b)
        ):
            elapsed[stage] += report.get("elapsed", 0)

            fragment = report["source_text"]
            start = report["start"]

            for fact in report.get("rejected", []):
                rejected.append({
                    **fact,
                    "stage": stage,
                    "chunk": index
                })

            for fact in report.get("verified", []):
                category = fact["category"]
                value = fact["value"]
                evidence = fact["evidence"]

                support = {
                    "stage": stage,
                    "chunk": index,
                    "evidence": evidence,
                    "reported_offset": fact["source_offset"]
                }

                candidate = {
                    "category": category,
                    "value": value,
                    "support": [support]
                }

                if category not in FIELDS or not evidence.strip():
                    rejected.append(candidate)
                    continue

                positions = spans(fragment, evidence)

                if not positions:
                    rejected.append(candidate)
                    continue

                if len(positions) != 1:
                    candidate["reason"] = "ambiguous_citation"
                    uncertain.append(candidate)
                    continue

                left, right = positions[0]
                left += start
                right += start

                support["source_start"] = left
                support["source_end"] = right

                if category == "people":
                    if re.fullmatch(
                        r"[^\W\d_]\.?", value.strip()
                    ):
                        candidate["reason"] = "isolated_initial"
                        uncertain.append(candidate)
                        continue

                    canonical, matches = find_person(
                        value, evidence
                    )

                    if len(matches) != 1:
                        candidate["reason"] = "ambiguous_person"
                        uncertain.append(candidate)
                        continue

                    support["reported_value"] = value
                    value = canonical

                    match = matches[0]
                    span = (
                        left + match.start(),
                        left + match.end()
                    )
                else:
                    span = (left, right)

                key = (
                    category,
                    normalize(value),
                    span
                )

                if key not in merged:
                    merged[key] = {
                        "category": category,
                        "value": value,
                        "source_start": span[0],
                        "source_end": span[1],
                        "support": []
                    }

                merged[key]["support"].append(support)

    if covered != len(text):
        raise RuntimeError("Документ обработан не полностью")

    extraction = {field: [] for field in FIELDS}

    for fact in sorted(
        merged.values(),
        key=lambda item: item["source_start"]
    ):
        stages = sorted({
            item["stage"]
            for item in fact["support"]
        })

        fact["stages"] = stages
        fact["found_by_both"] = len(stages) == 2

        extraction[fact["category"]].append(fact)

    counts = {
        field: len(extraction[field])
        for field in FIELDS
    }

    result = {
        "source": args.source.name,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "complete": True,
        "chunks": len(primary),
        "counts": counts,
        "extraction_seconds": {
            k: round(v, 2)
            for k, v in elapsed.items()
        },
        "extraction": extraction,
        "review_required": uncertain,
        "rejected": rejected
    }

    destination = (
        BASE / "results"
        / args.extractor.name
        / "resolved.json"
    )

    save_json(destination, result)

    print("========== СТАТИСТИКА ==========")
    print(json.dumps(counts, ensure_ascii=False, indent=2))

    print("\n========== ЛЮДИ ==========")

    for person in extraction["people"]:
        print(
            person["value"],
            "| Агенты:", ", ".join(person["stages"]),
            "| Цитаты:", len(person["support"])
        )

    print("\n========== СПОРНЫЕ СВЕДЕНИЯ ==========")

    for fact in uncertain:
        print(fact["value"], "|", fact["reason"])

    print("\nСпорных сведений:", len(uncertain))
    print("Отклонённых сведений:", len(rejected))
    print("Результат:", destination)


if __name__ == "__main__":
    main()
