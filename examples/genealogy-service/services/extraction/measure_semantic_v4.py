"""Reproducible CPU and scheduler comparison with synthetic, padded records only."""

import json
import statistics
import tempfile
import time
from pathlib import Path

import httpx
from genealogy_extraction.semantic_v4 import candidates
from verify_semantic_v4 import (
    ExtractionRequest,
    PrivateLedger,
    QwenSettings,
    SemanticPool,
    one,
    transport,
)

SURNAMES = (
    "Орехов",
    "Липин",
    "Токарев",
    "Мартов",
    "Серов",
    "Власов",
    "Сазонов",
    "Жуков",
    "Кондратов",
    "Зорин",
    "Воронов",
    "Лунин",
    "Марков",
    "Антонов",
    "Львов",
    "Кошкин",
    "Фокин",
    "Бобров",
    "Рудин",
    "Харитонов",
)


def family_fixture(count, size):
    source = ""
    mentions = {}
    facts = []
    for i, last in enumerate(SURNAMES[:count]):
        names = [
            f"Лев Ильич {last}",
            f"Анна Никитична {last}а",
            f"Петр Львович {last}",
            f"Мария Львовна {last}а",
        ]
        if source:
            source += "\r\n\r\n"
        begin = len(source)
        source += f"{names[0]} и {names[1]} поженились. Их сын {names[2]}. Их дочь {names[3]}."
        keys = []
        for j, name in enumerate(names):
            lo = source.index(name, begin)
            key = f"P{4 * i + j + 1:02}"
            mentions[key] = [[lo, lo + len(name)]]
            keys.append(key)
        facts.append(["spouse", keys[0], keys[1], None])
        facts.extend(["parent", kid, adult, None] for kid in keys[2:] for adult in keys[:2])
    if len(source) > size:
        raise ValueError("Fixture overflow")
    request = ExtractionRequest(
        source_id="fiction",
        document_id="sim",
        page_id="one",
        input_version_id="v1",
        text=source.ljust(size),
    )
    return request, dict(mentions=mentions, facts=facts, categories=["parent", "spouse"])


def names_template(req):
    # Supply participants visible in the window and omit all relationship proposals.
    if req.url.path == "/v1/chat/completions":
        prompt = json.loads(req.content)["messages"][0]["content"]
        source = prompt.split("Исходный текст:", 1)[-1]
        people = [
            [i, name, None, None]
            for i, (name, _, _) in enumerate(candidates(source, 0, len(source)), 1)
        ]
        reply = dict(people=people, parents=[], marriages=[], surname_changes=[])
        return httpx.Response(
            200,
            json=dict(
                choices=[
                    dict(
                        finish_reason="stop",
                        message=dict(role="assistant", content=json.dumps(reply)),
                    )
                ]
            ),
        )
    return transport("simulate", {}).handle_request(req)


class Counted(httpx.BaseTransport):
    def __init__(self, wire):
        self.wire = wire
        self.calls = 0

    def handle_request(self, request):
        self.calls += int(request.url.path == "/v1/chat/completions")
        return self.wire.handle_request(request)


def main():
    for length, n in [(1281, 2), (5183, 10), (10672, 20)]:
        req, gold = family_fixture(n, length)
        for version in ("3.3.6", "3.3.8", "4.0"):
            with tempfile.TemporaryDirectory() as tmp:
                pool = SemanticPool(
                    endpoints=[
                        dict(url=f"http://mock-{i}.invalid", model="fake", context_tokens=16384)
                        for i in range(2)
                    ],
                    database=Path(tmp) / "ledger.sqlite",
                    window_max_chars=1200,
                )
                settings = QwenSettings(
                    semantic_version=version, semantic_pool=pool, review_max_calls=0
                )
                wire = (
                    transport("simulate", {})
                    if version == "4.0"
                    else httpx.MockTransport(names_template)
                )

                times = []
                for trial in range(3):
                    counter = Counted(wire)
                    cfg = pool.model_copy(update={"database": Path(tmp) / f"trial-{trial}.sqlite"})
                    run_settings = settings.model_copy(update={"semantic_pool": cfg})
                    store = PrivateLedger(cfg, time.monotonic() + cfg.deadline_seconds)
                    run = one(req, run_settings, store, counter, gold)
                    times.append(round(run["seconds"], 4))
                print(
                    json.dumps(
                        dict(
                            version=version,
                            chars=length,
                            simulated=True,
                            plan_complete=run["plan_complete"],
                            seconds=times,
                            median=statistics.median(times),
                            maximum=max(times),
                            generations=counter.calls,
                            quotes_wrong=run["scores"]["bad_quotes"],
                            scores=run["scores"]["by_type"],
                        ),
                        sort_keys=True,
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
