"""Append-only Open List comparison decisions."""

import sqlalchemy as sa
from alembic import op

revision = "0011_openlist_reviews"
down_revision = "0010_imp01_source_text"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "openlist_reviews",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("mention_id", sa.Text(), nullable=False),
        sa.Column("local_record_id", sa.Text(), nullable=False),
        sa.Column("external_page_id", sa.BigInteger(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("source_title", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("revision_id", sa.BigInteger(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column(
            "reviewer_id", sa.Text(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("reviewer_login", sa.Text(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column(
            "previous_id", sa.Text(), sa.ForeignKey("openlist_reviews.id", ondelete="RESTRICT")
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.UniqueConstraint("mention_id", "external_page_id", "sequence"),
        sa.CheckConstraint("status IN ('confirmed','rejected','undecided')", name="status"),
        sa.CheckConstraint("sequence > 0 AND external_page_id > 0 AND revision_id > 0", name="ids"),
    )
    op.create_index(
        "ix_openlist_reviews_mention_history",
        "openlist_reviews",
        ["mention_id", "created_at", "id"],
    )


def downgrade():
    raise RuntimeError(
        "Open List decision history downgrade is disabled; restore a verified backup"
    )
