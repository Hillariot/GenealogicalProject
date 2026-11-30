"""Prevent an OCR job from referring to a page in another document."""

from alembic import op

revision = "0014_a052_job_page_integrity"
down_revision = "0013_a052_document_access"
branch_labels = None
depends_on = None

OLD = "fk_processing_jobs_ocr_page_id_document_pages"
NEW = "fk_processing_jobs_document_id_ocr_page_id_document_pages"


def upgrade():
    if not op.get_context().as_sql:
        from sqlalchemy import text

        invalid = (
            op.get_bind()
            .execute(
                text(
                    "SELECT j.id FROM processing_jobs j LEFT JOIN document_pages p "
                    "ON p.id=j.ocr_page_id AND p.document_id=j.document_id "
                    "WHERE j.ocr_page_id IS NOT NULL AND p.id IS NULL LIMIT 1"
                )
            )
            .first()
        )
        if invalid:
            raise RuntimeError(
                "Cross-document OCR job scope exists; repair it explicitly before upgrading. No history was changed."
            )
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA defer_foreign_keys = ON")
        with op.batch_alter_table(
            "processing_jobs",
            naming_convention={"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"},
        ) as batch:
            batch.drop_constraint(OLD, type_="foreignkey")
            batch.create_foreign_key(
                NEW,
                "document_pages",
                ["document_id", "ocr_page_id"],
                ["document_id", "id"],
                ondelete="RESTRICT",
            )
        if op.get_bind().exec_driver_sql("PRAGMA foreign_key_check").first():
            raise RuntimeError("Job page migration foreign key check failed")
        op.execute("PRAGMA defer_foreign_keys = OFF")
    else:
        op.drop_constraint(OLD, "processing_jobs", type_="foreignkey")
        op.create_foreign_key(
            NEW,
            "processing_jobs",
            "document_pages",
            ["document_id", "ocr_page_id"],
            ["document_id", "id"],
            ondelete="RESTRICT",
        )


def downgrade():
    raise RuntimeError("Job page integrity downgrade is disabled; preserve job history")
