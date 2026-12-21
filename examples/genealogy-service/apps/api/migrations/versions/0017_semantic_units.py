"""Private resumable NLP ledger and durable slot fencing."""

import sqlalchemy as sa
from alembic import op

revision = "0017_semantic_units"
down_revision = "0016_pdf_sources"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("processing_jobs", sa.Column("semantic_progress", sa.JSON(), nullable=True))
    op.create_table(
        "semantic_units",
        sa.Column(
            "job_id",
            sa.Text(),
            sa.ForeignKey("processing_jobs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("fingerprint", sa.Text(), primary_key=True),
        sa.Column("unit", sa.Text(), primary_key=True),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_table(
        "semantic_admission",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("state", sa.JSON(), nullable=False),
    )
    op.execute("INSERT INTO semantic_admission (id,state) VALUES (1,'{}')")


def downgrade():
    raise RuntimeError(
        "Semantic downgrade is disabled; preserve checkpoints or restore verified backup"
    )
