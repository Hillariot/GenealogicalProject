"""Durable outbox, worker fencing and active-document uniqueness.

Revision ID: 0002_a014
Revises: 0001_a012
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_a014"
down_revision = "0001_a012"
branch_labels = None
depends_on = None


def upgrade():
    if not op.get_context().as_sql:
        duplicates = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT document_id FROM processing_jobs WHERE status IN ('queued','running') GROUP BY document_id HAVING count(*) > 1 LIMIT 1"
                )
            )
            .first()
        )
        if duplicates:
            raise RuntimeError(
                "Multiple legacy active jobs for one document; resolve explicitly before upgrading. No jobs were deleted."
            )
    op.add_column(
        "processing_jobs",
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column("processing_jobs", sa.Column("lease_token", sa.String(32), nullable=True))
    op.add_column(
        "processing_jobs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "processing_jobs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "processing_jobs",
        sa.Column("rerun_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "processing_job_attempts", sa.Column("failure_code", sa.String(64), nullable=True)
    )
    op.create_index("ix_processing_jobs_lease_expires_at", "processing_jobs", ["lease_expires_at"])
    op.create_index(
        "uq_processing_jobs_active_document",
        "processing_jobs",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
        sqlite_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_table(
        "job_outbox",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("attempt_id", sa.Text(), nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "next_publish_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("publication_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_job_outbox"),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["processing_job_attempts.id"],
            name="fk_job_outbox_attempt_id_processing_job_attempts",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("attempt_id", name="uq_job_outbox_attempt_id"),
        sa.CheckConstraint("publication_count >= 0", name="ck_job_outbox_publication_nonnegative"),
    )
    op.create_index("ix_job_outbox_due", "job_outbox", ["consumed_at", "next_publish_at"])


def downgrade():
    raise RuntimeError(
        "Queue history/outbox downgrade is disabled; preserve retained records and restore an explicitly verified backup instead."
    )
