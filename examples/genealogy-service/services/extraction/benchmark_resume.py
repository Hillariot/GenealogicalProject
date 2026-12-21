"""Offline deterministic load probe; run with either revision on PYTHONPATH."""

import argparse
import json
import random
import re
import tempfile
import time
import tracemalloc
from pathlib import Path

import httpx
from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_contract import PROMPT
from genealogy_extraction.semantic_queue import Store


class LocalLedger(Store):
    """Simulated persistence for profiling; job fencing is tested separately in API."""

    seconds = 0

    def seconds_left(self):
        return 3600

    def reserve(self, tokens, role):
        pass

    def open(self, key, compatible_keys=()):
        self.key = key
        plan = self.update(key, lambda record: record.get("plan", []))
        rows = [self.update(key + str(bounds[0]), lambda record: record.copy()) for bounds in plan]
        return plan, [r for r in rows if r]

    def save(self, rows, plan, progress):
        start = time.perf_counter()
        if plan:
            self.update(self.key, lambda record: record.update(plan=plan))
        for key, row in rows.items():

            def replace(record, row=row):
                record.clear()
                record.update(row)

            self.update(self.key + key, replace)
        self.seconds += time.perf_counter() - start


def document(size, seed):
    rng = random.Random(seed)
    records = []
    for _ in range(size // 4000):
        name = (
            "Иван Петрович "
            + rng.choice(["Б", "В", "К"])
            + "".join(rng.choices("абвгдежзиклмнопрсту", k=6))
            + "ов"
        )
        records.append(
            f"{name} родился 1 июля 1900 года."
            + rng.choice(["\n", " "])
            + "Сведения из архива. " * 190
            + "\n\n"
        )
    text = "".join(records)
    return text + " " * (size - len(text)), len(records)


def run(size, n, delay, seed, *, profile_memory=True, node_delays=None):
    text, count = document(size, seed)
    names = re.compile(r"(Иван Петрович [А-Я][а-я]+) родился")
    gold = set(names.findall(text))

    def handle(req):
        data = json.loads(req.content)
        if req.url.path == "/apply-template":
            return httpx.Response(200, json=dict(prompt=data["messages"][0]["content"]))
        if req.url.path == "/tokenize":
            return httpx.Response(200, json=dict(tokens=[0] * (len(data["content"]) // 3)))
        source = data["messages"][0]["content"].removeprefix(PROMPT)
        people = [[i + 1, name, "1900-07-01", None] for i, name in enumerate(names.findall(source))]
        answer = dict(people=people, parents=[], marriages=[], surname_changes=[])
        time.sleep(node_delays[req.url.host] if node_delays else delay)
        return httpx.Response(
            200,
            json=dict(
                choices=[dict(finish_reason="stop", message=dict(content=json.dumps(answer)))],
                usage=dict(prompt_tokens=len(source) // 3, completion_tokens=30 * len(people) + 15),
            ),
        )

    with tempfile.TemporaryDirectory() as tmp:
        cfg = SemanticPool(
            database=Path(tmp) / "jobs.db",
            endpoints=[
                dict(url=f"http://node-{i}.invalid", context_tokens=16384, max_tokens=4096)
                for i in range(n)
            ],
            window_max_chars=8192,
            max_calls=1024,
            max_tokens=20000000,
            deadline_seconds=1800,
        )
        client = QwenClient(QwenSettings(semantic_pool=cfg), transport=httpx.MockTransport(handle))
        provider = SemanticExtractor(client)
        provider.semantic_store = LocalLedger(cfg)
        req = ExtractionRequest(
            source_id="bench",
            document_id="doc",
            page_id="page",
            input_version_id="v1",
            document_type="other",
            text=text,
        )
        if profile_memory:
            tracemalloc.start()
        start = time.perf_counter()
        result = provider.extract(req)
        elapsed = time.perf_counter() - start
        peak = tracemalloc.get_traced_memory()[1] if profile_memory else None
        if profile_memory:
            tracemalloc.stop()
        d = result.diagnostics
        assert {m.original_text for m in result.mentions} == gold and len(result.mentions) == len(
            result.facts
        ) == count
        assert all(
            f.predicate == "birth_date" and f.value.value == "1900-07-01" for f in result.facts
        )
        assert d.semantic_covered_chars == size
        return dict(
            size=size,
            nodes=n,
            delays=node_delays or [delay] * n,
            seconds=elapsed,
            peak_python=peak,
            bytes_db=cfg.database.stat().st_size,
            save=provider.semantic_store.seconds,
            calls=d.total_generation_calls,
            tokens=d.total_prompt_tokens + d.total_completion_tokens,
            facts=count,
            stages=d.semantic_stages,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sizes", type=int, nargs="+", default=[10000, 50000, 100000, 250000, 500000, 1000000]
    )
    parser.add_argument("--nodes", type=int, default=4)
    parser.add_argument("--delay", type=float, default=0.01)
    parser.add_argument(
        "--node-delays", type=float, nargs="+", help="Seconds per mock endpoint, in order"
    )
    parser.add_argument(
        "--no-tracemalloc",
        action="store_true",
        help="Measure scheduling without tracing Python allocations",
    )
    parser.add_argument("--seed", type=int, default=33)
    args = parser.parse_args()
    delays = None
    if args.node_delays:
        if len(args.node_delays) != args.nodes or min(args.node_delays) < 0:
            parser.error("Provide one nonnegative delay per node")
        delays = {f"node-{i}.invalid": d for i, d in enumerate(args.node_delays)}
    for size in args.sizes:
        print(
            json.dumps(
                run(
                    size,
                    args.nodes,
                    args.delay,
                    args.seed,
                    profile_memory=not args.no_tracemalloc,
                    node_delays=delays,
                )
            ),
            flush=True,
        )
