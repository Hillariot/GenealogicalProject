"""Retain the immutable PDF source behind rendered document pages."""

import sqlalchemy as sa
from alembic import op

revision = "0016_pdf_sources"
down_revision = "0015_nlp_reuse_scope"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().dialect.name == "sqlite":
        op.execute(
            "ALTER TABLE document_pages ADD COLUMN pdf_file_id TEXT REFERENCES stored_files(id)"
        )
    else:
        op.add_column("document_pages", sa.Column("pdf_file_id", sa.Text(), nullable=True))
        op.create_foreign_key(
            "fk_document_pages_pdf_file_id_stored_files",
            "document_pages",
            "stored_files",
            ["pdf_file_id"],
            ["id"],
        )
    op.create_index("ix_document_pages_pdf_file_id", "document_pages", ["pdf_file_id"])


def downgrade():
    raise RuntimeError(
        "PDF source downgrade is disabled; retain source provenance or restore a verified backup"
    )
