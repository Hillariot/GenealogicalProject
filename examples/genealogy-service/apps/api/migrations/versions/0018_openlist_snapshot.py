"""Pin OpenList researcher decisions to an immutable archive snapshot."""

import sqlalchemy as sa
from alembic import op

revision = "0018_openlist_snapshot"
down_revision = "0017_semantic_units"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("openlist_reviews", sa.Column("snapshot_id", sa.Text(), nullable=True))


def downgrade():
    raise RuntimeError("OpenList snapshot downgrade is disabled; preserve reviewed provenance")
