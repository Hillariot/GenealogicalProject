"""Persist the page scope of single-page recognition jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0007_ocr03_page_scope"
down_revision = "0006_c025_relationships"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().dialect.name == "sqlite":
        op.execute(
            "ALTER TABLE processing_jobs ADD COLUMN ocr_page_id TEXT "
            "CONSTRAINT fk_processing_jobs_ocr_page_id_document_pages "
            "REFERENCES document_pages(id)"
        )
        return
    op.add_column("processing_jobs", sa.Column("ocr_page_id", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_processing_jobs_ocr_page_id_document_pages",
        "processing_jobs",
        "document_pages",
        ["ocr_page_id"],
        ["id"],
    )


def downgrade():
    raise RuntimeError("OCR job scope downgrade is disabled; preserve job history")
