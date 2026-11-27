"""Tabular ingestion over the existing local ASGI, filesystem and evidence store."""

import sqlite3
from contextlib import closing

import pytest
from genealogy_api.document_text import CSV, SQLITE
from genealogy_api.models import Document, MatchDecision, MatchingMention
from genealogy_api.service_errors import ServiceError
from genealogy_api.tabular_source import inspect_tables, open_source
from test_database import empty_store as empty_store
from test_database import store as store
from test_imp01_imports import redis_endpoint as redis_endpoint
from test_imp01_imports import results
from test_results import api as api
from test_results import q as q
from test_results import r as r
from test_uploads import count, objects, upload

DOCS = "/api/v1/documents"
TABULAR = f"{DOCS}/tabular"

local = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)


def tabular(r, stage, filename, content, **fields):
    return upload(r, filename=filename, content=content, fields=fields, url=f"{TABULAR}/{stage}")


@local
def test_cp1251_csv_import_reviews_exact_mapping_and_keeps_duplicate_names(r):
    data = (
        "код;имя;рождение;место;отец\n"
        "i1;Иван Петров;1870;Астрахань;\n"
        "i2;Иван Петров;02.11.1901;;i1\n"
    ).encode("cp1251")
    preview = tabular(r, "preview", "family.csv", data)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "format": "csv",
        "delimiter": ";",
        "tables": [
            {
                "name": "CSV",
                "columns": ["код", "имя", "рождение", "место", "отец"],
                "rows": [
                    ["i1", "Иван Петров", "1870", "Астрахань", ""],
                    ["i2", "Иван Петров", "02.11.1901", "", "i1"],
                ],
            }
        ],
    }
    mapping = (
        '{"people_table":"CSV","people":{"id":"код","name":"имя",'
        '"birth_date":"рождение","birth_place":"место","father_id":"отец"}}'
    )
    response = tabular(r, "review", "family.csv", data, mapping=mapping)
    assert response.status_code == 200, response.text
    review = response.json()
    assert review["person_count"] == 2 and review["relationship_count"] == 1
    assert review["warnings"] and count(r, Document) == 0
    assert not objects(r)

    fields = {"title": "Семейная таблица", "mapping": mapping, "review_sha256": review["sha256"]}
    changed = {**fields, "mapping": mapping.replace('"birth_place":"место",', "")}
    assert tabular(r, "confirm", "family.csv", data, **changed).status_code == 409
    assert count(r, Document) == 0

    saved = tabular(r, "confirm", "family.csv", data, **fields)
    assert saved.status_code == 201, saved.text
    doc = saved.json()
    assert tabular(r, "confirm", "family.csv", data, **fields).json()["id"] == doc["id"]
    assert count(r, MatchingMention) == 2 and count(r, MatchDecision) == 0
    assert len(objects(r)) == 1
    page = doc["pages"][0]
    downloaded = r.client.get(f"{DOCS}/{doc['id']}/pages/{page['id']}/original")
    assert downloaded.content == data
    entry = results(r, doc["id"])["extraction"]["payload"]
    assert entry["tabular"]["people_rows"]["i2"] == {"table": "CSV", "row": 3}
    assert entry["tabular"]["person_ids"]["i1"] != entry["tabular"]["person_ids"]["i2"]
    assert [f["value"]["value"] for f in entry["data"]["facts"]] == [
        "1870",
        "Астрахань",
        "1901-11-02",
    ]
    edges = r.client.get("/api/v1/relationships", params={"document_id": doc["id"]}).json()["items"]
    assert len(edges) == 1 and edges[0]["type"] == "parent"
    assert edges[0]["result"]["tabular"] == {"table": "CSV", "row": 3}
    assert (
        r.client.post(f"{DOCS}/{doc['id']}/process", json={"kind": "integration"}).status_code
        == 409
    )


def sqlite_example(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA page_size=1024")
        db.execute('CREATE TABLE "People "" archive" (id INTEGER, name TEXT, town TEXT)')
        db.execute('CREATE TABLE "Edges" ("from" INTEGER, "to" INTEGER, "type" TEXT)')
        db.executemany(
            'INSERT INTO "People "" archive" VALUES (?, ?, ?)',
            [(1, "Anna", "Kazan"), (2, "Lev", None), (3, "Ilya", None)],
        )
        db.executemany('INSERT INTO "Edges" VALUES (?, ?, ?)', [(1, 2, "spouse"), (2, 3, "parent")])
        db.execute('CREATE VIEW "People view" AS SELECT name FROM "People "" archive"')
        db.commit()
    return path.read_bytes()


@local
def test_sqlite_tables_are_mapped_to_existing_people_and_relations(r, tmp_path):
    path = tmp_path / "external.db"
    original = sqlite_example(path)
    preview = tabular(r, "preview", "family.db", original)
    assert preview.status_code == 200, preview.text
    tables = preview.json()["tables"]
    assert [table["name"] for table in tables] == ["Edges", 'People " archive']
    assert tables[1]["rows"][1] == ["2", "Lev", None]
    mapping = (
        '{"people_table":"People \\" archive","people":{"id":"id","name":"name","residence":"town"},'
        '"relationships_table":"Edges","relationships":{"subject":"from","target":"to","kind":"type"}}'
    )
    response = tabular(r, "review", "family.sqlite3", original, mapping=mapping)
    assert response.status_code == 200, response.text
    review = response.json()
    assert review["person_count"] == 3 and review["relationship_count"] == 2
    assert count(r, Document) == 0
    saved = tabular(
        r,
        "confirm",
        "family.sqlite",
        original,
        title="SQLite",
        mapping=mapping,
        review_sha256=review["sha256"],
    )
    assert saved.status_code == 201, saved.text
    document = saved.json()
    doc = document["id"]
    artifact = results(r, doc)["extraction"]["payload"]
    assert artifact["tabular"]["format"] == "sqlite"
    assert artifact["tabular"]["people_rows"]["2"] == {"table": 'People " archive', "row": 2}
    response = r.client.get("/api/v1/relationships", params={"document_id": doc})
    assert response.status_code == 200, response.text
    assert {edge["type"] for edge in response.json()["items"]} == {"spouse", "parent"}
    assert path.read_bytes() == original == objects(r)[0].read_bytes()


@local
def test_sql_dump_and_truncated_sqlite_are_rejected(r, tmp_path):
    dump = tabular(r, "preview", "dump.db", b"CREATE TABLE people (id INT);")
    assert dump.status_code == 415
    corrupt = tabular(r, "preview", "broken.sqlite", sqlite_example(tmp_path / "test.sqlite")[:-1])
    assert corrupt.status_code == 422
    assert count(r, Document) == 0 and not objects(r)


@pytest.mark.parametrize("separator", [",", "\t", "|"])
def test_csv_other_separators(separator):
    raw = f'id{separator}name\n1{separator}"Анна"\n'.encode()
    preview = inspect_tables(raw, CSV)
    assert preview["delimiter"] == separator
    assert preview["tables"][0]["rows"] == [["1", "Анна"]]


def test_csv_uneven_rows_report_format_error():
    with pytest.raises(ServiceError, match="Число полей CSV"):
        inspect_tables(b"id;name\n1;Anna\n2\n", CSV)


def test_sqlite_excludes_generated_columns_and_blocks_writes(tmp_path):
    path = tmp_path / "generated.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE people (name TEXT, generated TEXT AS (upper(name)))")
        db.execute("INSERT INTO people (name) VALUES ('Anna')")
        db.commit()
    original = path.read_bytes()
    assert inspect_tables(original, SQLITE)["tables"][0]["columns"] == ["name"]
    with open_source(original, SQLITE) as source:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            source.connection.execute("DELETE FROM people")
        assert list(source.rows("people", ["name"], 1)) == [(1, ("Anna",))]
    assert original == path.read_bytes()
