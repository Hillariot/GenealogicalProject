"""C-01 matching evidence, indexed projections and researcher decisions. Preserve 0001–0004."""

import sqlalchemy as sa
from alembic import op

revision = "0005_c015"
down_revision = "0004_a016"
branch_labels = None
depends_on = None


def fk(target):
    return sa.ForeignKey(target, ondelete="RESTRICT")


def col(name, *args, **kwargs):
    return sa.Column(name, *args, nullable=False, **kwargs)


def identity():
    return [
        col("id", sa.Text(), primary_key=True),
        col("created_at", sa.DateTime(timezone=True), server_default=sa.func.current_timestamp()),
    ]


def upgrade():
    op.create_table(
        "matching_mentions",
        col("id", sa.Text(), primary_key=True),
        col("page_id", sa.Text(), fk("document_pages.id")),
    )
    op.create_index("ix_matching_mentions_page_id", "matching_mentions", ["page_id"])
    op.create_table(
        "matching_pages",
        col("page_id", sa.Text(), fk("document_pages.id"), primary_key=True),
        sa.Column("extraction_id", sa.Text(), fk("artifact_versions.id")),
        sa.Column("text_id", sa.Text(), fk("artifact_versions.id")),
    )
    op.create_table(
        "matching_records",
        col("id", sa.Text(), primary_key=True),
        col("mention_id", sa.Text(), fk("matching_mentions.id")),
        col("document_id", sa.Text()),
        col("page_id", sa.Text()),
        col("extraction_id", sa.Text(), fk("artifact_versions.id")),
        col("text_id", sa.Text(), fk("artifact_versions.id")),
        col("source_signature", sa.Text()),
        col("prepared", sa.JSON()),
        sa.UniqueConstraint("extraction_id", "mention_id"),
        sa.ForeignKeyConstraint(
            ["document_id", "page_id"],
            ["document_pages.document_id", "document_pages.id"],
            ondelete="RESTRICT",
        ),
    )
    for column in ("mention_id", "page_id", "extraction_id"):
        op.create_index("ix_matching_records_" + column, "matching_records", [column])
    op.create_table(
        "matching_keys",
        col("record_id", sa.Text(), fk("matching_records.id"), primary_key=True),
        col("kind", sa.Text(), primary_key=True),
        col("value", sa.Text(), primary_key=True),
    )
    op.create_index("ix_matching_keys_lookup", "matching_keys", ["kind", "value", "record_id"])
    op.create_table(
        "match_proposals",
        *identity(),
        col("left_mention_id", sa.Text(), fk("matching_mentions.id")),
        col("right_mention_id", sa.Text(), fk("matching_mentions.id")),
        col("status", sa.Text(), server_default="proposed"),
        sa.UniqueConstraint("left_mention_id", "right_mention_id"),
        sa.CheckConstraint("left_mention_id < right_mention_id", name="canonical_pair"),
        sa.CheckConstraint("status IN ('proposed','confirmed','rejected')", name="status"),
    )
    for column in ("left_mention_id", "right_mention_id"):
        op.create_index("ix_match_proposals_" + column, "match_proposals", [column])
    op.create_table(
        "match_revisions",
        *identity(),
        col("proposal_id", sa.Text(), fk("match_proposals.id")),
        col("revision", sa.Integer()),
        col("fingerprint", sa.Text()),
        col("left_record_id", sa.Text(), fk("matching_records.id")),
        col("right_record_id", sa.Text(), fk("matching_records.id")),
        col("score", sa.Float()),
        col("result", sa.JSON()),
        sa.UniqueConstraint("proposal_id", "revision"),
        sa.UniqueConstraint("proposal_id", "fingerprint"),
        sa.UniqueConstraint("proposal_id", "id"),
        sa.CheckConstraint("score >= 0 AND score <= 100", name="score"),
    )
    op.create_index("ix_match_revisions_proposal_id", "match_revisions", ["proposal_id"])
    op.create_table(
        "match_decisions",
        *identity(),
        col("proposal_id", sa.Text(), fk("match_proposals.id")),
        col("revision_id", sa.Text()),
        col("reviewer_id", sa.Text(), fk("users.id")),
        col("action", sa.Text()),
        col("previous_status", sa.Text()),
        sa.Column("reason", sa.Text()),
        sa.ForeignKeyConstraint(
            ["proposal_id", "revision_id"],
            ["match_revisions.proposal_id", "match_revisions.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("action IN ('confirm','reject')", name="action"),
        sa.CheckConstraint(
            "previous_status IN ('proposed','confirmed','rejected')", name="previous_status"
        ),
    )
    op.create_index("ix_match_decisions_proposal_id", "match_decisions", ["proposal_id"])
    op.create_index(
        "ix_artifact_matching_head",
        "artifact_versions",
        ["page_id", "artifact_kind", "created_at", "id"],
    )
    dialect = op.get_bind().dialect.name
    for table in (
        "matching_mentions",
        "matching_records",
        "matching_keys",
        "match_revisions",
        "match_decisions",
    ):
        if dialect == "postgresql":
            op.execute(
                f"CREATE FUNCTION {table}_immutable_fn() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'matching evidence is append-only'; END $$"
            )
            op.execute(
                f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION {table}_immutable_fn()"
            )
        elif dialect == "sqlite":
            for operation in ("UPDATE", "DELETE"):
                op.execute(
                    f"CREATE TRIGGER {table}_immutable_{operation.lower()} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'matching evidence is append-only'); END"
                )


def downgrade():
    raise RuntimeError(
        "Matching history downgrade is disabled; export and review evidence explicitly"
    )
