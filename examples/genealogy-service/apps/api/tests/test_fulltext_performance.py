"""Synthetic C-03.2 schema benchmark. Opt-in disposable PostgreSQL fixture only.

Run with C033_BENCHMARK_OUTPUT pointing to a report JSON to preserve measurements.
No wall-clock SLA assertions; assert index availability/use for selective retrieval.
"""

import json
import os
import statistics
import time
from pathlib import Path

import pytest
from genealogy_search import SearchQuery
from genealogy_search.fulltext import prepare_text
from genealogy_search.indexing import normalize_index_text
from genealogy_search.postgres import candidate_sql
from sqlalchemy import text
from test_database import empty_store as empty_store
from test_database import store as store

COMMON = "Архивная опись содержит сведения о продаже земли. " * 12
RARE = "Редкомаркеръ Объявленіе въ селѣ. "


def populate(connection, first, last):
    params = dict(
        first=first,
        last=last,
        common=COMMON,
        rare=RARE,
        normalized=normalize_index_text(COMMON),
        normalized_rare=normalize_index_text(RARE),
    )
    if first == 1:
        for sql in [
            "INSERT INTO documents(id, kind, title, source_id) VALUES ('bench-doc','newspaper','Synthetic C-03.3','bench-source')",
            "INSERT INTO stored_files(id,storage_key,mime_type,size_bytes,sha256) VALUES ('bench-original','bench-original','image/tiff',1,repeat('a',64))",
            "INSERT INTO processing_jobs(id,document_id,kind,status,stage) VALUES ('bench-job','bench-doc','recognition','queued','pending')",
            "INSERT INTO processing_job_attempts(id,job_id,document_id,attempt_number,status,stage) VALUES ('bench-attempt','bench-job','bench-doc',1,'queued','pending')",
        ]:
            connection.execute(text(sql))
    for sql in [
        "INSERT INTO stored_files(id,storage_key,mime_type,size_bytes,sha256) SELECT 'f-'||i, 'synthetic/f-'||i, 'application/json', 1, repeat('b',64) FROM generate_series(CAST(:first AS integer),CAST(:last AS integer)) i",
        "INSERT INTO document_pages(id,document_id,page_number,original_file_id) SELECT 'p-'||lpad(i::text,8,'0'), 'bench-doc', i, 'bench-original' FROM generate_series(CAST(:first AS integer),CAST(:last AS integer)) i",
        "INSERT INTO artifact_versions(id,document_id,page_id,attempt_id,file_id,artifact_kind,origin) SELECT 'v-'||i, 'bench-doc', 'p-'||lpad(i::text,8,'0'), 'bench-attempt', 'f-'||i, 'recognition', 'automatic' FROM generate_series(CAST(:first AS integer),CAST(:last AS integer)) i",
        "INSERT INTO search_pages(page_id,document_id,source_id,text_id,correction_ids,fingerprint,current,state,source_metadata) SELECT 'p-'||lpad(i::text,8,'0'), 'bench-doc', 'bench-source', 'v-'||i, '[]'::jsonb, repeat('c',64), true, 'current', '{\"document_type\":\"newspaper\"}'::jsonb FROM generate_series(CAST(:first AS integer),CAST(:last AS integer)) i",
        "INSERT INTO search_text_chunks(page_id,ordinal,start,finish,original_text,normalized_text,search_vector) SELECT 'p-'||lpad(i::text,8,'0'),0,0,length(value),value,normalized,to_tsvector('simple',normalized) FROM (SELECT i, :common || CASE WHEN (i % 997 = 0 OR i = 1) THEN :rare ELSE '' END AS value, :normalized || CASE WHEN (i % 997 = 0 OR i = 1) THEN ' ' || :normalized_rare ELSE '' END AS normalized FROM generate_series(CAST(:first AS integer),CAST(:last AS integer)) i) s",
    ]:
        connection.execute(text(sql), params)


def test_synthetic_plans_and_scaling_on_real_migrated_index(store):
    engine = store[0]
    if engine.dialect.name != "postgresql":
        pytest.skip("EXPLAIN ANALYZE requires disposable PostgreSQL")
    output = {
        "synthetic": True,
        "scope": "candidate SQL only; excludes artifact IO, HTTP and concurrency",
        "samples": [],
    }
    with engine.connect() as connection:
        output["postgres_version"] = connection.scalar(text("SHOW server_version"))
        output["planner_enable_seqscan"] = connection.scalar(text("SHOW enable_seqscan"))
        assert output["planner_enable_seqscan"] == "on"
        output["index_definitions"] = list(
            connection.scalars(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname=current_schema() AND tablename='search_text_chunks'"
                )
            )
        )
        connection.commit()
    previous = 0
    for size in (100, 1000, 10000):
        with engine.begin() as connection:
            populate(connection, previous + 1, size)
            connection.execute(text("ANALYZE search_pages"))
            connection.execute(text("ANALYZE search_text_chunks"))
        previous = size
        for label, query, prefix in [
            ("selective", "редкомаркер", False),
            ("common", "архивная", False),
            ("multiword", "редкомаркер селе", False),
            ("phrase_candidates", '"объявление в селе"', False),
            ("prefix", "редком", True),
        ]:
            sql, params = candidate_sql(
                prepare_text(SearchQuery(text=query), prefix=prefix), budget=100
            )
            times = []
            with engine.connect() as connection:
                plan = connection.scalar(
                    text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql), params
                )
                for _ in range(7):
                    started = time.perf_counter()
                    rows = connection.execute(text(sql), params).all()
                    times.append((time.perf_counter() - started) * 1000)
                assert len(rows) <= 101
                sample = dict(
                    pages=size,
                    case=label,
                    returned_candidates=len(rows),
                    median_ms=round(statistics.median(times), 3),
                    min_ms=round(min(times), 3),
                    max_ms=round(max(times), 3),
                    explain=plan,
                )
                output["samples"].append(sample)
    selective = next(
        s for s in output["samples"] if s["pages"] == 10000 and s["case"] == "selective"
    )
    assert "ix_search_text_chunks_vector" in json.dumps(selective["explain"])
    output["query_sql"] = candidate_sql(prepare_text(SearchQuery(text="редкомаркер")))[0]
    destination = os.getenv("C033_BENCHMARK_OUTPUT")
    if destination:
        path = Path(destination).resolve()
        allowed = Path(__file__).resolve().parents[3] / "services/search/benchmarks"
        if not path.is_relative_to(allowed) or path.suffix != ".json":
            raise ValueError("Benchmark output must be a JSON beneath services/search/benchmarks")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(path)
