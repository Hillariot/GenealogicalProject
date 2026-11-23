"""Synthetic SQL projection ingestion/size measurements; excludes OCR and artifact IO."""

import json
import os
import platform
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from test_database import empty_store as empty_store
from test_database import store as store
from test_fulltext_performance import populate
from test_matches import matching as matching
from test_uploads import api as api


def test_projection_ingestion_and_index_sizes(store):
    engine = store[0]
    if engine.dialect.name != "postgresql":
        pytest.skip("Real disposable PostgreSQL required")
    report = dict(
        synthetic=True,
        scope="SQL projection insertion, not production indexer/worker throughput",
        platform=platform.platform(),
        python=platform.python_version(),
        samples=[],
    )
    previous = 0
    for pages in (100, 1000, 10000):
        started = time.perf_counter()
        with engine.begin() as connection:
            populate(connection, previous + 1, pages)
        ingestion_ms = (time.perf_counter() - started) * 1000
        with engine.connect() as connection:
            sizes = (
                connection.execute(
                    text(
                        "SELECT tablename, pg_relation_size(quote_ident(schemaname)||'.'||quote_ident(tablename)) AS table_bytes, pg_indexes_size(quote_ident(schemaname)||'.'||quote_ident(tablename)) AS index_bytes, pg_total_relation_size(quote_ident(schemaname)||'.'||quote_ident(tablename)) AS total_bytes FROM pg_tables WHERE schemaname=current_schema() AND tablename IN ('search_pages','search_mentions','search_text_chunks','search_backfills') ORDER BY tablename"
                    )
                )
                .mappings()
                .all()
            )
            count = connection.scalar(text("SELECT count(*) FROM search_pages"))
            version = connection.scalar(text("SHOW server_version"))
        assert count == pages and len(sizes) == 4
        report["samples"].append(
            dict(
                pages=pages,
                inserted_pages=pages - previous,
                sql_ingestion_ms=round(ingestion_ms, 3),
                total_index_bytes=sum(row["index_bytes"] for row in sizes),
                relations=[dict(row) for row in sizes],
            )
        )
        previous = pages
    report["postgres_version"] = version
    destination = os.getenv("C038_CAPACITY_OUTPUT")
    if destination:
        path = Path(destination).resolve()
        allowed = Path(__file__).resolve().parents[1] / "benchmarks"
        if not path.is_relative_to(allowed) or path.suffix != ".json":
            raise ValueError("Capacity output must be JSON beneath search/benchmarks")
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(path)


def test_combined_filter_latency_and_candidate_io_growth(matching):
    import statistics

    from genealogy_search import (
        CombinedConfig,
        CombinedQuery,
        DateCriterion,
        KinshipCriterion,
        NameCriterion,
        PlaceCriterion,
        backend_combined_search,
    )
    from sqlalchemy import event
    from test_matches import seed_page
    from test_queue import run
    from test_relationships import decide, parent

    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real disposable PostgreSQL required")
    _, _, relation = parent(m)
    response, _ = decide(m, relation)
    assert response.status_code == 200
    for _ in range(9):
        seed_page(m, "Петров Иван Петрович родился около 1860 года; место рождения: Тула")
    name = NameCriterion(surname="Петров")
    queries = dict(
        name=CombinedQuery(name=name),
        date=CombinedQuery(
            name=name,
            dates=(
                DateCriterion(semantic="birth", date=dict(value="1860", precision="approximate")),
            ),
        ),
        place=CombinedQuery(name=name, places=(PlaceCriterion(semantic="birth", value="Тула"),)),
        confirmed_relative=CombinedQuery(
            name=name,
            relatives=(
                KinshipCriterion(
                    role="parent", mention_id=relation["source_endpoint"], requirement="preferred"
                ),
            ),
        ),
    )
    records = []
    for budget in (1, 3, 10):
        search = backend_combined_search(m.results, config=CombinedConfig(candidate_budget=budget))
        for label, query in queries.items():
            elapsed, counts = [], []
            for _ in range(3):
                statements = []

                def capture(*args, statements=statements):
                    statements.append(args[2])

                event.listen(m.database.engine.sync_engine, "before_cursor_execute", capture)
                try:
                    start = time.perf_counter()
                    result = run(search.search(query))
                    elapsed.append((time.perf_counter() - start) * 1000)
                finally:
                    event.remove(m.database.engine.sync_engine, "before_cursor_execute", capture)
                counts.append(len(statements))
                assert result.examined_pages == budget and result.items
                assert result.truncated == (budget < 10)
            records.append(
                dict(
                    corpus_pages=10,
                    candidate_budget=budget,
                    case=label,
                    median_search_ms=round(statistics.median(elapsed), 3),
                    sql_statement_counts=counts,
                    returned=len(result.items),
                    truncated=result.truncated,
                )
            )
    destination = os.getenv("C038_PROFILE_OUTPUT")
    if destination:
        path = Path(destination).resolve()
        allowed = Path(__file__).resolve().parents[1] / "benchmarks"
        if not path.is_relative_to(allowed) or path.suffix != ".json":
            raise ValueError("Profile output must be JSON beneath search/benchmarks")
        report = dict(
            synthetic=True,
            scope="Ten immutable Backend pages, three warm runs, actual CombinedSearch including artifact IO; not a concurrency load test",
            samples=records,
        )
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(path)
