"""Upgrade existing data and reject invalid ownership/document-page references."""

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from test_database import config
from test_database import empty_store as empty_store


def upgrade(connection, revision="head"):
    cfg = config()
    cfg.attributes["connection"] = connection
    command.upgrade(cfg, revision)


def legacy_rows(connection):
    connection.execute(text("INSERT INTO users(id,login) VALUES ('owner','owner')"))
    connection.execute(
        text(
            "INSERT INTO documents(id,kind,title) VALUES ('a','other','Retain A'),('b','other','Retain B')"
        )
    )
    connection.execute(
        text(
            "INSERT INTO stored_files(id,storage_key,mime_type,size_bytes,sha256) "
            "VALUES ('original','original/test','image/png',10,:sha)"
        ),
        {"sha": "0" * 64},
    )
    connection.execute(
        text(
            "INSERT INTO document_pages(id,document_id,page_number,original_file_id) "
            "VALUES ('page-a','a',1,'original'),('page-b','b',1,'original')"
        )
    )


def test_upgrade_retains_shared_documents_jobs_attempts_and_indexes(empty_store):
    engine = empty_store[0]
    with engine.begin() as connection:
        upgrade(connection, "0012_openlist_imports")
        legacy_rows(connection)
        connection.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,ocr_page_id) VALUES ('job','a','recognition','page-a')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO processing_job_attempts(id,document_id,job_id,attempt_number) VALUES ('attempt','a','job',1)"
            )
        )
    with engine.begin() as connection:
        upgrade(connection)
        upgrade(connection)
        rows = connection.execute(
            text("SELECT id,visibility,owner_id,title FROM documents ORDER BY id")
        ).all()
        assert rows == [("a", "shared", None, "Retain A"), ("b", "shared", None, "Retain B")]
        assert (
            connection.scalar(text("SELECT ocr_page_id FROM processing_jobs WHERE id='job'"))
            == "page-a"
        )
        assert (
            connection.scalar(text("SELECT job_id FROM processing_job_attempts WHERE id='attempt'"))
            == "job"
        )
        assert (
            connection.scalar(text("SELECT reuse_user_id FROM processing_jobs WHERE id='job'"))
            is None
        )
        indexes = {index["name"] for index in inspect(connection).get_indexes("documents")}
        assert {
            "ix_documents_kind",
            "ix_documents_source_id",
            "ix_documents_owner_created",
            "ix_documents_visibility_created",
        } <= indexes
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "0015_nlp_reuse_scope"
        )
        if engine.dialect.name == "sqlite":
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []


@pytest.mark.parametrize(
    "visibility,owner", [("private", None), ("private", "missing-user"), ("unknown", "owner")]
)
def test_database_rejects_invalid_document_access_metadata(empty_store, visibility, owner):
    engine = empty_store[0]
    with engine.begin() as connection:
        upgrade(connection)
        connection.execute(text("INSERT INTO users(id,login) VALUES ('owner','owner')"))
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents(id,kind,title,visibility,owner_id) VALUES ('invalid','other','Invalid',:visibility,:owner)"
            ),
            {"visibility": visibility, "owner": owner},
        )
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM documents")) == 0


def test_database_rejects_an_ocr_page_from_another_document(empty_store):
    engine = empty_store[0]
    with engine.begin() as connection:
        upgrade(connection)
        legacy_rows(connection)
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,ocr_page_id) VALUES ('invalid','a','recognition','page-b')"
            )
        )
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,ocr_page_id) VALUES ('valid','a','recognition','page-a')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,ocr_page_id) VALUES ('whole-document','b','recognition',NULL)"
            )
        )
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM processing_jobs")) == 2


def test_inconsistent_legacy_job_stops_upgrade_without_rewriting_history(empty_store):
    engine = empty_store[0]
    with engine.begin() as connection:
        upgrade(connection, "0013_a052_document_access")
        legacy_rows(connection)
        connection.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,ocr_page_id) VALUES ('legacy-invalid','a','recognition','page-b')"
            )
        )
    with (
        pytest.raises(RuntimeError, match="Cross-document OCR job scope"),
        engine.begin() as connection,
    ):
        upgrade(connection)
    with engine.connect() as connection:
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "0013_a052_document_access"
        )
        assert (
            connection.scalar(
                text("SELECT ocr_page_id FROM processing_jobs WHERE id='legacy-invalid'")
            )
            == "page-b"
        )


def test_0015_upgrade_from_0014_retains_legacy_job_without_reuse(empty_store):
    engine = empty_store[0]
    with engine.begin() as connection:
        upgrade(connection, "0014_a052_job_page_integrity")
        legacy_rows(connection)
        connection.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,ocr_page_id) "
                "VALUES ('legacy-0014','a','recognition','page-a')"
            )
        )
    with engine.begin() as connection:
        upgrade(connection, "0015_nlp_reuse_scope")
        upgrade(connection, "0015_nlp_reuse_scope")
        assert connection.execute(
            text(
                "SELECT document_id,kind,ocr_page_id,reuse_user_id "
                "FROM processing_jobs WHERE id='legacy-0014'"
            )
        ).one() == ("a", "recognition", "page-a", None)
        assert connection.scalar(text("SELECT count(*) FROM nlp_response_cache")) == 0
        assert {"snapshot_id", "payload", "expires_at"} <= {
            column["name"] for column in inspect(connection).get_columns("nlp_response_cache")
        }
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "0015_nlp_reuse_scope"
        )
