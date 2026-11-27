"""Allow an authenticated source-text artifact to start a page's version history."""

from alembic import op

revision = "0010_imp01_source_text"
down_revision = "0009_fix02_deletion"
branch_labels = None
depends_on = None

NAME = "ck_artifact_versions_provenance"
CHECK = (
    "(origin = 'automatic' AND attempt_id IS NOT NULL AND author_id IS NULL) OR "
    "(origin = 'researcher' AND author_id IS NOT NULL AND "
    "(parent_version_id IS NOT NULL OR (artifact_kind = 'source_text' AND "
    "page_id IS NOT NULL AND attempt_id IS NULL)))"
)


def upgrade():
    if op.get_context().dialect.name != "sqlite":
        op.drop_constraint(op.f(NAME), "artifact_versions", type_="check")
        op.create_check_constraint(op.f(NAME), "artifact_versions", CHECK)
        return

    # SQLite test databases require table recreation for CHECK changes.
    op.execute("PRAGMA defer_foreign_keys = ON")
    with op.batch_alter_table("artifact_versions") as batch:
        batch.drop_constraint(op.f(NAME), type_="check")
        batch.create_check_constraint(op.f(NAME), CHECK)
    op.execute(
        "CREATE TRIGGER artifact_versions_no_update BEFORE UPDATE ON artifact_versions "
        "BEGIN SELECT RAISE(ABORT, 'Artifact versions are append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER artifact_versions_no_delete BEFORE DELETE ON artifact_versions "
        "WHEN NOT EXISTS (SELECT 1 FROM document_purge_scope "
        "WHERE table_name='artifact_versions' AND row_id=OLD.id) "
        "BEGIN SELECT RAISE(ABORT, 'history is append-only outside scoped document deletion'); END"
    )
    if op.get_bind().exec_driver_sql("PRAGMA foreign_key_check").first():
        raise RuntimeError("Artifact migration foreign key check failed")
    op.execute("PRAGMA defer_foreign_keys = OFF")


def downgrade():
    raise RuntimeError("Source history downgrade is disabled; restore a verified backup")
