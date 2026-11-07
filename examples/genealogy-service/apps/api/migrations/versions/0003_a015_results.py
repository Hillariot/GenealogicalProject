"""Immutable result payloads and frozen extraction inputs; initial migrations remain frozen."""

import sqlalchemy as sa
from alembic import op

revision = "0003_a015"
down_revision = "0002_a014"
branch_labels = None
depends_on = None


def upgrade():
    if not op.get_context().as_sql:
        duplicate = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT attempt_id FROM artifact_versions WHERE origin='automatic' AND page_id IS NOT NULL GROUP BY attempt_id,page_id,artifact_kind HAVING count(*)>1 LIMIT 1"
                )
            )
            .first()
        )
        if duplicate:
            raise RuntimeError(
                "Duplicate legacy automatic artifacts; reconcile explicitly before upgrade"
            )
    op.add_column("processing_jobs", sa.Column("input_version_ids", sa.JSON(), nullable=True))
    op.create_table(
        "artifact_payloads",
        sa.Column("artifact_version_id", sa.Text(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("artifact_version_id", name="pk_artifact_payloads"),
        sa.ForeignKeyConstraint(
            ["artifact_version_id"],
            ["artifact_versions.id"],
            ondelete="RESTRICT",
            name="fk_artifact_payloads_artifact_version_id_artifact_versions",
        ),
    )
    op.create_index(
        "uq_artifact_automatic_page_kind",
        "artifact_versions",
        ["attempt_id", "page_id", "artifact_kind"],
        unique=True,
        postgresql_where=sa.text("origin = 'automatic' AND page_id IS NOT NULL"),
        sqlite_where=sa.text("origin = 'automatic' AND page_id IS NOT NULL"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE TRIGGER artifact_payloads_immutable BEFORE UPDATE OR DELETE ON artifact_payloads FOR EACH ROW EXECUTE FUNCTION reject_artifact_mutation()"
        )
    elif op.get_bind().dialect.name == "sqlite":
        for action in ["UPDATE", "DELETE"]:
            op.execute(
                f"CREATE TRIGGER artifact_payloads_no_{action.lower()} BEFORE {action} ON artifact_payloads BEGIN SELECT RAISE(ABORT, 'Artifact payloads are append-only'); END"
            )


def downgrade():
    raise RuntimeError(
        "Result history downgrade is disabled; restore an explicitly verified backup"
    )
