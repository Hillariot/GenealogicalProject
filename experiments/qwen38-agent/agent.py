import argparse
import hashlib
import json
import time
import urllib.request
from pathlib import Path
from context_memory import select_context, render_context

BASE = Path.home() / "istoki-qwen38-agent"
API = "http://127.0.0.1:18083"

CHUNK_CHARS = 1000
OVERLAP = 120
MAX_INPUT = 400
MAX_OUTPUT = 600
MAX_MEMORY_EXTRA = 80
MAX_CONTEXT_INPUT = 450

FIELDS = ("people", "dates", "events", "relationships")

SYSTEM = (
    "Извлекай из исторического текста имена и фамилии людей, "
    "даты, события и родственные отношения. "
    "Извлекай даты и события, даже если в тексте нет людей. "
    "Учитывай неполные даты, диапазоны дат и исторические формулировки. "
    "Не выдумывай имена, отчества, годы, события и родство. "
    "Не устанавливай родство только по фамилии. "
    "В evidence приводи точную цитату из исходного текста. "
    "Пустой массив возвращай только при отсутствии "
    "соответствующих сведений. "
    "Возвращай только JSON."
)

ITEM = {
    "type": "object",
    "properties": {
        "value": {"type": "string"},
        "evidence": {"type": "string"}
    },
    "required": ["value", "evidence"],
    "additionalProperties": False
}

SCHEMA = {
    "type": "object",
    "properties": {
        k: {"type": "array", "items": ITEM}
        for k in FIELDS
    },
    "required": list(FIELDS),
    "additionalProperties": False
}

http = urllib.request.build_opener(
    urllib.request.ProxyHandler({})
)


def api(endpoint, payload=None, timeout=30):
    data = None
    if payload is not None:
        data = json.dumps(
            payload, ensure_ascii=False
        ).encode("utf-8")

    req = urllib.request.Request(
        API + endpoint,
        data=data,
        headers={"Content-Type": "application/json"}
    )

    with http.open(req, timeout=timeout) as response:
        return json.load(response)


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    temporary.replace(path)


def messages(fragment, context=None):
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": render_context(fragment, context)}
    ]


def token_count(fragment, context=None):
    rendered = api("/apply-template", {
        "messages": messages(fragment, context),
        "chat_template_kwargs": {"enable_thinking": False},
        "reasoning_effort": "none"
    })["prompt"]

    return len(api("/tokenize", {
        "content": rendered
    })["tokens"])


def split_text(text):
    start = 0

    while start < len(text):
        end = min(start + CHUNK_CHARS, len(text))

        while True:
            if end < len(text):
                boundary = text.rfind(
                    "\n", start + (end - start) // 2, end
                )
                if boundary > start:
                    end = boundary + 1

            fragment = text[start:end]
            tokens = token_count(fragment)

            if tokens <= MAX_INPUT:
                break

            if end - start <= 100:
                raise RuntimeError("Не удалось сократить контекст")

            end = start + int((end - start) * 0.8)

        yield start, end, fragment, tokens

        if end == len(text):
            break

        start = max(start + 1, end - OVERLAP)


def extract(fragment, model, context=None, output_limit=MAX_OUTPUT):
    return api("/v1/chat/completions", {
        "model": model,
        "messages": messages(fragment, context),
        "chat_template_kwargs": {"enable_thinking": False},
        "reasoning_effort": "none",
        "response_format": {
            "type": "json_schema",
            "schema": SCHEMA
        },
        "temperature": 0,
        "max_tokens": output_limit,
        "stream": False
    }, timeout=300)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--limit", type=int, default=2)
    parser.add_argument("--memory", action="store_true")
    args = parser.parse_args()

    raw = args.source.read_bytes()

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251")

    model = api("/v1/models")["data"][0]["id"]

    settings = {
        "model": model,
        "system": SYSTEM,
        "schema": SCHEMA,
        "chunk": CHUNK_CHARS,
        "overlap": OVERLAP,
        "input": MAX_INPUT,
        "output": MAX_OUTPUT,
        "version": 1
    }

    if args.memory:
        settings["memory"] = {
            "version": 1,
            "max_extra": MAX_MEMORY_EXTRA,
            "max_input": MAX_CONTEXT_INPUT,
            "module_sha256": hashlib.sha256(
                (Path(__file__).parent / "context_memory.py").read_bytes()
            ).hexdigest()
        }

    identity = json.dumps(settings, sort_keys=True)

    digest = hashlib.sha256(
        raw + identity.encode()
    ).hexdigest()[:16]

    cache = BASE / "cache" / f"{args.source.stem}-{digest}"
    cache.mkdir(parents=True, exist_ok=True)

    print("Документ:", args.source.name)
    print("Символов:", len(text))
    print("Модель:", model)
    print("Кеш:", cache)

    processed = 0

    for index, chunk in enumerate(split_text(text), 1):
        start, end, fragment, tokens = chunk
        target = cache / f"chunk_{index:04d}.json"

        if target.exists():
            print(f"Фрагмент {index}: взят из кеша")
            continue

        print(
            f"\nФрагмент {index}: "
            f"{start}:{end}, вход {tokens} токенов",
            flush=True
        )

        context = []
        context_tokens = tokens

        if args.memory:
            for candidate in select_context(
                cache, index, fragment
            ):
                trial = context + [candidate]
                count = token_count(fragment, trial)

                if (
                    count <= MAX_CONTEXT_INPUT
                    and count - tokens <= MAX_MEMORY_EXTRA
                ):
                    context = trial
                    context_tokens = count

        print("Фактов из памяти:", len(context))
        print("Вход с памятью:", context_tokens)

        if context:
            print(json.dumps(context, ensure_ascii=False))

        began = time.monotonic()
        previous_log = BASE / "logs" / f"{digest}-{index}.json"
        limits = (MAX_OUTPUT, 1000)

        if previous_log.exists():
            previous = json.loads(
                previous_log.read_text(encoding="utf-8")
            )
            if previous["choices"][0]["finish_reason"] == "length":
                limits = (1000,)

        for output_limit in limits:
            print("Лимит генерации:", output_limit)

            response = extract(
                fragment, model, context, output_limit
            )
            choice = response["choices"][0]

            if choice["finish_reason"] != "length":
                break

            save_json(
                BASE / "logs" /
                f"{digest}-{index}-limit{output_limit}.json",
                response
            )

            print("Достигнут лимит генерации")
        content = choice["message"].get("content", "")

        if choice["finish_reason"] != "stop":
            save_json(BASE / "logs" / f"{digest}-{index}.json",
                      response)
            raise RuntimeError(
                "Ответ не завершён. Фрагмент не закеширован."
            )

        result = json.loads(content)
        verified = []
        rejected = []

        for category in FIELDS:
            for entry in result[category]:
                evidence = entry["evidence"]
                fact = {
                    "category": category,
                    "value": entry["value"],
                    "evidence": evidence
                }

                pos = fragment.find(evidence)

                if evidence.strip() and pos >= 0:
                    fact["source_offset"] = start + pos
                    verified.append(fact)
                else:
                    rejected.append(fact)

        report = {
            "chunk": index,
            "start": start,
            "end": end,
            "source_text": fragment,
            "model": model,
            "context_memory": context,
            "estimated_input_tokens": context_tokens,
            "output_limit_used": output_limit,
            "extraction": result,
            "verified": verified,
            "rejected": rejected,
            "usage": response.get("usage"),
            "elapsed": round(time.monotonic() - began, 2)
        }

        save_json(target, report)

        print(json.dumps(result, ensure_ascii=False, indent=2))
        print("Подтверждённых цитат:", len(verified))
        print("Отклонённых цитат:", len(rejected))
        print("Время:", report["elapsed"], "с")
        print("Сохранено:", target)

        processed += 1
        if args.limit > 0 and processed >= args.limit:
            break

    print("\nНовых обработанных фрагментов:", processed)


if __name__ == "__main__":
    main()
