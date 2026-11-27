"""Add receipts for transactional imports of selected Open List assertions."""

import sqlalchemy as sa
from alembic import op

revision = "0012_openlist_imports"
down_revision = "0011_openlist_reviews"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "openlist_imports",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("mention_id", sa.Text(), nullable=False),
        sa.Column(
            "review_id",
            sa.Text(),
            sa.ForeignKey("openlist_reviews.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "author_id", sa.Text(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("request_sha256", sa.String(64), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_openlist_imports_mention_history",
        "openlist_imports",
        ["mention_id", "created_at", "id"],
    )


def downgrade():
    raise RuntimeError("Open List import history downgrade is disabled; restore a verified backup")
