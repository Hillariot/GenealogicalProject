"""Reproducible synthetic retrieval benchmark; NOT identity accuracy or a load test."""

import hashlib
import json
import os
import statistics
import time
import tracemalloc
from pathlib import Path

import pytest
from genealogy_matching.models import TextVersion
from genealogy_search import (
    NameSearchConfig,
    SearchPage,
    SearchQuery,
    page_name_hits,
    prepare_names,
)
from genealogy_search.person_postgres import PostgresPersonSearch, names_candidate_sql
from sqlalchemy import text
from test_database import empty_store as empty_store
from test_database import run_case
from test_database import store as store
from test_fulltext_performance import populate

CASES = (
    "Петров Иван Иванович",
    "Пѣтровъ Иванъ Ивановичъ",
    "Петро Иван Иванович",
    "Петрров Иван Иванович",
    "Петпов Иван Иванович",
    "Петрво Иван Иванович",
    "Петрoв Иван Иванович",
    "Петрова Иван Иванович",
    "Петренко Иван Иванович",
    "Потпав Иван Иванович",
)


def set_values(connection):
    from genealogy_search.indexing import normalize_index_text

    for i, value in enumerate(CASES, 1):
        connection.execute(
            text(
                "UPDATE search_text_chunks SET original_text=:value,normalized_text=:normalized,search_vector=to_tsvector('simple',:normalized),finish=length(:value) WHERE page_id=:page"
            ),
            dict(value=value, normalized=normalize_index_text(value), page=f"p-{i:08d}"),
        )
    connection.execute(text("ANALYZE search_pages"))
    connection.execute(text("ANALYZE search_text_chunks"))
    connection.execute(text("ANALYZE search_mentions"))


def plan_nodes(plan):
    yield plan
    for child in plan.get("Plans", []):
        yield from plan_nodes(child)


def test_synthetic_exact_baseline_index_plans_and_memory(store):
    engine = store[0]
    if engine.dialect.name != "postgresql":
        pytest.skip("Synthetic benchmark requires disposable PostgreSQL")
    output = {
        "synthetic": True,
        "scope": "Spelling retrieval on 10 labelled fixtures plus synthetic distractors; identities deliberately unassessed",
        "true_positive_pages": [f"p-{i:08d}" for i in range(1, 8)],
        "deliberate_false_positive": "p-00000008: Петрова is a different surname but one edit from Петров",
        "samples": [],
    }
    queries = {
        mode: SearchQuery(surname="Петров", given_name="Иван", patronymic="Иванович", mode=mode)
        for mode in ("exact", "normal", "fuzzy")
    }
    config = NameSearchConfig(candidate_budget=10)
    prepared = {mode: prepare_names(q, config) for mode, q in queries.items()}
    output["config"] = config.model_dump(mode="json")
    output["expansions"] = {
        mode: sum(len(t.lexemes) for p in prep.patterns for t in p)
        for mode, prep in prepared.items()
    }
    previous = 0
    for size in (100, 1000, 10000):
        with engine.begin() as connection:
            populate(connection, previous + 1, size)
            set_values(connection)
        previous = size
        for mode, prep in prepared.items():
            sql, parameters = names_candidate_sql(prep, budget=10)
            with engine.connect() as connection:
                if size == 100 and mode == "exact":
                    output["postgres_version"] = connection.scalar(text("SHOW server_version"))
                    output["planner_enable_seqscan"] = connection.scalar(
                        text("SHOW enable_seqscan")
                    )
                    output["indexes"] = list(
                        connection.scalars(
                            text(
                                "SELECT indexdef FROM pg_indexes WHERE schemaname=current_schema() AND tablename IN ('search_mentions','search_text_chunks')"
                            )
                        )
                    )
                plan = connection.scalar(
                    text("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + sql), parameters
                )
                elapsed = []
                for _ in range(5):
                    begin = time.perf_counter()
                    rows = connection.execute(text(sql), parameters).mappings().all()
                    elapsed.append((time.perf_counter() - begin) * 1000)
                loaded = []
                tracemalloc.start()
                verified = []
                for row in rows[:10]:
                    value = connection.scalar(
                        text(
                            "SELECT original_text FROM search_text_chunks WHERE page_id=:page AND ordinal=0"
                        ),
                        dict(page=row["page_id"]),
                    )
                    version = TextVersion(
                        id=row["text_id"],
                        document_id=row["document_id"],
                        page_id=row["page_id"],
                        source_id=row["source_id"],
                        text=value,
                        sha256=hashlib.sha256(value.encode()).hexdigest(),
                    )
                    loaded.append(row["page_id"])
                    if page_name_hits(SearchPage(text_version=version, current=True), prep):
                        verified.append(row["page_id"])
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
            expected = set(output["true_positive_pages"])
            found = set(verified)
            tp, fp, fn = len(expected & found), len(found - expected), len(expected - found)
            sample = dict(
                pages=size,
                mode=mode,
                candidates=len(rows),
                originals_loaded=len(loaded),
                verified=sorted(verified),
                true_positives=tp,
                false_positives=fp,
                false_negatives=fn,
                precision=tp / (tp + fp) if tp + fp else 0,
                recall=tp / len(expected),
                median_sql_ms=round(statistics.median(elapsed), 3),
                peak_verification_bytes=peak,
                plan=plan,
            )
            output["samples"].append(sample)
            assert len(rows) <= 11 and len(loaded) <= 10
            if mode == "fuzzy":
                assert (tp, fp, fn) == (7, 1, 0)
            elif mode == "exact":
                assert (tp, fp, fn) == (1, 0, 6)
            else:
                assert (tp, fp, fn) == (2, 0, 5)
    large = next(s for s in output["samples"] if s["pages"] == 10000 and s["mode"] == "fuzzy")
    assert output["planner_enable_seqscan"] == "on"
    assert any("vector" in n.get("Index Name", "") for n in plan_nodes(large["plan"][0]["Plan"]))

    # Exercise the actual async adapter with a synthetic loader and count source IO.
    # Immutable ResultService loading is independently covered by integration tests.
    async def action(database):
        loaded = []

        async def load_page(session, row):
            loaded.append(row["page_id"])
            value = await session.scalar(
                text(
                    "SELECT original_text FROM search_text_chunks WHERE page_id=:page AND ordinal=0"
                ),
                dict(page=row["page_id"]),
            )
            version = TextVersion(
                id=row["text_id"],
                document_id=row["document_id"],
                page_id=row["page_id"],
                source_id=row["source_id"],
                text=value,
                sha256=hashlib.sha256(value.encode()).hexdigest(),
            )
            return SearchPage(text_version=version, current=True)

        search = PostgresPersonSearch(
            database, load_page, config=NameSearchConfig(candidate_budget=2)
        )
        batch = await search.search(queries["fuzzy"])
        assert batch.examined_pages == len(loaded) == 2 and batch.next_cursor
        output["actual_adapter_first_batch"] = {
            "loaded_pages": len(loaded),
            "corpus_pages": 10000,
            "budget": 2,
            "has_cursor": batch.next_cursor is not None,
        }

    with engine.begin() as connection:
        for i, value in enumerate(CASES, 1):
            connection.execute(
                text(
                    "UPDATE search_pages SET source_metadata=CAST(:metadata AS json) WHERE page_id=:page"
                ),
                dict(
                    metadata=json.dumps(
                        {"text_sha256": hashlib.sha256(value.encode()).hexdigest()}
                    ),
                    page=f"p-{i:08d}",
                ),
            )
    run_case(store, action)
    destination = os.getenv("C034_BENCHMARK_OUTPUT")
    if destination:
        path = Path(destination).resolve()
        allowed = Path(__file__).resolve().parents[1] / "benchmarks"
        if not path.is_relative_to(allowed) or path.suffix != ".json":
            raise ValueError("Output must be beneath services/search/benchmarks")
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(path)
