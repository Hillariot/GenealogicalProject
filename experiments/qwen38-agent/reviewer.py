import argparse
import hashlib
import json
import time
from pathlib import Path

from agent import api, save_json, BASE, ITEM

FIELDS = ("people", "dates", "relationships")

SYSTEM = (
    "Ты исследователь исторических документов. "
    "Найди все упоминания конкретных людей, "
    "включая фамилии без имени, инициалы, "
    "подписи авторов газетных статей и должностных лиц. "
    "Извлекай даты рождения, смерти, брака "
    "и другие даты, связанные с конкретными людьми. "
    "Извлекай явно указанные родственные отношения. "
    "Не выдумывай имена, даты и родство. "
    "Не извлекай общую политическую статистику. "
    "Для каждого сведения приводи точную цитату "
    "из текущего текста в evidence. "
    "Возвращай только JSON."
)

SCHEMA = {
    "type": "object",
    "properties": {
        field: {"type": "array", "items": ITEM}
        for field in FIELDS
    },
    "required": list(FIELDS),
    "additionalProperties": False
}


def review(report, model):
    fragment = report["source_text"]

    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": fragment}
    ]

    common = {
        "messages": messages,
        "chat_template_kwargs": {
            "enable_thinking": False
        },
        "reasoning_effort": "none"
    }

    rendered = api(
        "/apply-template", common
    )["prompt"]

    tokens = len(api(
        "/tokenize", {"content": rendered}
    )["tokens"])

    print("Входных токенов:", tokens)

    if tokens > 450:
        raise RuntimeError(
            "Превышен безопасный размер входа"
        )

    began = time.monotonic()

    for limit in (600, 1000):
        response = api("/v1/chat/completions", {
            **common,
            "model": model,
            "response_format": {
                "type": "json_schema",
                "schema": SCHEMA
            },
            "temperature": 0,
            "max_tokens": limit,
            "stream": False
        }, timeout=300)

        choice = response["choices"][0]

        if choice["finish_reason"] != "length":
            break

    if choice["finish_reason"] != "stop":
        raise RuntimeError(
            "Reviewer не завершил ответ"
        )

    result = json.loads(
        choice["message"]["content"]
    )

    verified = []
    rejected = []

    for category in FIELDS:
        for entry in result[category]:
            evidence = entry["evidence"]
            pos = fragment.find(evidence)

            fact = {
                "category": category,
                "value": entry["value"],
                "evidence": evidence
            }

            if evidence.strip() and pos >= 0:
                fact["source_offset"] = (
                    report["start"] + pos
                )
                verified.append(fact)
            else:
                rejected.append(fact)

    return {
        "chunk": report["chunk"],
        "start": report["start"],
        "end": report["end"],
        "source_text": fragment,
        "model": model,
        "stage": "review",
        "extraction": result,
        "verified": verified,
        "rejected": rejected,
        "usage": response.get("usage"),
        "output_limit_used": limit,
        "elapsed": round(
            time.monotonic() - began, 2
        )
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("cache", type=Path)
    parser.add_argument("--chunk", type=int)
    args = parser.parse_args()

    model = api("/v1/models")["data"][0]["id"]

    identity = hashlib.sha256(
        json.dumps(
            [SYSTEM, SCHEMA, model, 450, 600, 1000],
            sort_keys=True
        ).encode()
    ).hexdigest()[:12]

    target = (
        BASE / "review"
        / args.cache.name
        / identity
    )

    files = sorted(
        args.cache.glob("chunk_*.json")
    )

    if args.chunk is not None:
        files = [
            p for p in files
            if p.name ==
            f"chunk_{args.chunk:04d}.json"
        ]

    if not files:
        raise SystemExit("Фрагменты не найдены")

    for path in files:
        destination = target / path.name

        if destination.exists():
            print(path.name, "взят из кеша Reviewer")
            continue

        report = json.loads(
            path.read_text(encoding="utf-8")
        )

        if report["model"] != model:
            raise RuntimeError(
                "Модель отличается от первого прохода"
            )

        print("\n========== REVIEW ==========")
        print("Фрагмент:", report["chunk"])

        result = review(report, model)
        save_json(destination, result)

        print(json.dumps(
            result["extraction"],
            ensure_ascii=False,
            indent=2
        ))

        print("Подтверждённых цитат:",
              len(result["verified"]))
        print("Отклонённых цитат:",
              len(result["rejected"]))
        print("Время:", result["elapsed"], "с")
        print("Сохранено:", destination)


if __name__ == "__main__":
    main()
