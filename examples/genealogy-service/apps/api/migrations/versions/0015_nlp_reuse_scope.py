"""Add trusted job scope and managed private NLP cache without rewriting old rows."""

import sqlalchemy as sa
from alembic import op

revision = "0015_nlp_reuse_scope"
down_revision = "0014_a052_job_page_integrity"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().dialect.name == "sqlite":
        op.execute("ALTER TABLE processing_jobs ADD COLUMN reuse_user_id TEXT REFERENCES users(id)")
    else:
        op.add_column("processing_jobs", sa.Column("reuse_user_id", sa.Text(), nullable=True))
        op.create_foreign_key(
            "fk_processing_jobs_reuse_user_id_users",
            "processing_jobs",
            "users",
            ["reuse_user_id"],
            ["id"],
        )
    op.create_table(
        "nlp_response_cache",
        sa.Column(
            "document_id",
            sa.Text(),
            sa.ForeignKey("documents.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "user_id", sa.Text(), sa.ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
        ),
        sa.Column("cache_key", sa.String(160), primary_key=True),
        sa.Column("snapshot_id", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("size_bytes >= 0", name="size_nonnegative"),
    )
    op.create_index("ix_nlp_response_cache_expires_at", "nlp_response_cache", ["expires_at"])


def downgrade():
    raise RuntimeError(
        "NLP reuse downgrade is disabled; keep the additive schema and use a compatible reader or verified backup"
    )
