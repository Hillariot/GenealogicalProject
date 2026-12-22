"""Persist safe, lease-fenced relationship publication progress."""

import sqlalchemy as sa
from alembic import op

revision = "0019_relationship_progress"
down_revision = "0018_openlist_snapshot"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("processing_jobs", sa.Column("relationship_progress", sa.JSON(), nullable=True))


def downgrade():
    raise RuntimeError("Relationship progress downgrade is disabled; preserve job history")
