"""Add rebuildable OCR/mention projections. Preserve existing artifacts and C ledgers."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_c032_search"
down_revision = "0007_ocr03_page_scope"
branch_labels = None
depends_on = None


def col(name, type_, *args, **kwargs):
    return sa.Column(name, type_, *args, nullable=False, **kwargs)


def fk(target):
    return sa.ForeignKey(target, ondelete="RESTRICT")


def upgrade():
    vector = postgresql.TSVECTOR().with_variant(sa.Text(), "sqlite")
    op.create_table(
        "search_pages",
        col("page_id", sa.Text(), primary_key=True),
        col("document_id", sa.Text()),
        sa.Column("source_id", sa.Text()),
        sa.Column("text_id", sa.Text(), fk("artifact_versions.id")),
        sa.Column("extraction_id", sa.Text(), fk("artifact_versions.id")),
        col("correction_ids", sa.JSON()),
        col("fingerprint", sa.String(64)),
        col("current", sa.Boolean()),
        col("state", sa.String(16)),
        sa.Column("error_code", sa.String(64)),
        col("source_metadata", sa.JSON()),
        col("indexed_at", sa.DateTime(timezone=True), server_default=sa.func.current_timestamp()),
        sa.ForeignKeyConstraint(
            ["document_id", "page_id"],
            ["document_pages.document_id", "document_pages.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("state IN ('current','stale','failed','no_text')", name="state"),
    )
    op.create_index("ix_search_pages_document_id", "search_pages", ["document_id"])
    op.create_index("ix_search_pages_source_id", "search_pages", ["source_id"])
    op.create_index("ix_search_pages_state_page", "search_pages", ["state", "page_id"])
    op.create_table(
        "search_text_chunks",
        col("page_id", sa.Text(), fk("search_pages.page_id"), primary_key=True),
        col("ordinal", sa.Integer(), primary_key=True),
        col("start", sa.Integer()),
        col("finish", sa.Integer()),
        col("original_text", sa.Text()),
        col("normalized_text", sa.Text()),
        sa.Column("search_vector", vector),
        sa.CheckConstraint(
            "ordinal >= 0 AND start >= 0 AND finish > start AND length(original_text) <= 16384",
            name="bounds",
        ),
    )
    op.create_index(
        "ix_search_text_chunks_vector",
        "search_text_chunks",
        ["search_vector"],
        postgresql_using="gin",
    )
    op.create_table(
        "search_mentions",
        col("page_id", sa.Text(), fk("search_pages.page_id"), primary_key=True),
        col("mention_id", sa.Text(), primary_key=True),
        sa.Column("original_name", sa.Text()),
        sa.Column("effective_name", sa.Text()),
        col("normalized_name", sa.Text()),
        sa.Column("surname", sa.Text()),
        sa.Column("given_name", sa.Text()),
        sa.Column("patronymic", sa.Text()),
        col("facts", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
        sa.Column("search_vector", vector),
    )
    op.create_index("ix_search_mentions_name", "search_mentions", ["normalized_name"])
    op.create_index(
        "ix_search_mentions_vector", "search_mentions", ["search_vector"], postgresql_using="gin"
    )
    op.create_table(
        "search_backfills",
        col("id", sa.Text(), primary_key=True),
        col("created_at", sa.DateTime(timezone=True), server_default=sa.func.current_timestamp()),
        col("cursor", sa.Text()),
        col("high_watermark", sa.Text()),
        col("completed", sa.Boolean()),
        col("scanned", sa.Integer()),
        col("changed", sa.Integer()),
        col("failed", sa.Integer()),
    )
    if op.get_context().dialect.name != "postgresql":
        return
    # Metadata edits acquire the same document lock as publishers/backfill before invalidation.
    op.execute("""CREATE FUNCTION search_source_changed() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE doc text;
    BEGIN
      IF TG_TABLE_NAME = 'documents' THEN doc := NEW.id;
      ELSE doc := COALESCE(NEW.document_id, OLD.document_id); END IF;
      PERFORM id FROM documents WHERE id=doc FOR UPDATE;
      UPDATE search_pages SET current=false, state='stale', error_code='SOURCE_CHANGED' WHERE document_id=doc;
      RETURN NULL;
    END $$""")
    op.execute(
        "CREATE TRIGGER search_document_changed AFTER UPDATE ON documents FOR EACH ROW EXECUTE FUNCTION search_source_changed()"
    )
    op.execute(
        "CREATE TRIGGER search_archive_changed AFTER INSERT OR UPDATE OR DELETE ON archive_references FOR EACH ROW EXECUTE FUNCTION search_source_changed()"
    )
    op.execute(
        "CREATE TRIGGER search_page_changed AFTER UPDATE ON document_pages FOR EACH ROW EXECUTE FUNCTION search_source_changed()"
    )
    op.execute("""CREATE FUNCTION search_artifact_changed() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      PERFORM id FROM documents WHERE id=NEW.document_id FOR UPDATE;
      UPDATE search_pages SET current=false, state='stale', error_code='ARTIFACT_CHANGED' WHERE page_id=NEW.page_id;
      RETURN NULL;
    END $$""")
    op.execute(
        "CREATE TRIGGER search_artifact_changed AFTER INSERT ON artifact_versions FOR EACH ROW EXECUTE FUNCTION search_artifact_changed()"
    )


def downgrade():
    raise RuntimeError("Search projection downgrade is disabled; preserve source history")
