"""Scoped irreversible document purge, durable cleanup and reused-ID fencing."""

import sqlalchemy as sa
from alembic import op

revision = "0009_fix02_deletion"
down_revision = "0008_c032_search"
branch_labels = None
depends_on = None

# Table, existing PG/SQLite delete trigger, authorized parent scope, OLD field.
GUARDS = [
    (
        "artifact_versions",
        "artifact_versions_immutable",
        "artifact_versions_no_delete",
        "artifact_versions",
        "id",
    ),
    (
        "artifact_payloads",
        "artifact_payloads_immutable",
        "artifact_payloads_no_delete",
        "artifact_versions",
        "artifact_version_id",
    ),
    *[
        (t, t + "_immutable", t + "_immutable_delete", t, "id")
        for t in (
            "matching_mentions",
            "matching_records",
            "match_revisions",
            "relation_runs",
            "relation_revisions",
        )
    ],
    (
        "matching_keys",
        "matching_keys_immutable",
        "matching_keys_immutable_delete",
        "matching_records",
        "record_id",
    ),
    (
        "match_decisions",
        "match_decisions_immutable",
        "match_decisions_immutable_delete",
        "match_proposals",
        "proposal_id",
    ),
    (
        "relation_dependencies",
        "relation_dependencies_immutable",
        "relation_dependencies_immutable_delete",
        "relation_revisions",
        "revision_id",
    ),
    (
        "relation_evidence",
        "relation_evidence_immutable",
        "relation_evidence_immutable_delete",
        "relation_revisions",
        "revision_id",
    ),
    (
        "relation_decisions",
        "relation_decisions_immutable",
        "relation_decisions_immutable_delete",
        "relation_proposals",
        "proposal_id",
    ),
    ("relation_proposals", "relation_identity", "relation_no_delete", "relation_proposals", "id"),
]


def upgrade():
    op.create_table(
        "document_deletions",
        sa.Column("document_id", sa.Text(), primary_key=True),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.current_timestamp(),
            nullable=False,
        ),
    )
    op.create_table(
        "document_purge_scope",
        sa.Column(
            "document_id",
            sa.Text(),
            sa.ForeignKey("document_deletions.document_id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("table_name", sa.Text(), primary_key=True),
        sa.Column("row_id", sa.Text(), primary_key=True),
    )
    op.create_table(
        "pending_file_deletions",
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("storage_key", sa.Text(), primary_key=True),
        sa.Column(
            "document_id",
            sa.Text(),
            sa.ForeignKey("document_deletions.document_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("mime_type", sa.String(255), nullable=False),
        sa.CheckConstraint(
            "kind IN ('original','result')", name=op.f("ck_pending_file_deletions_kind")
        ),
        sa.CheckConstraint(
            "size_bytes >= 0", name=op.f("ck_pending_file_deletions_size_nonnegative")
        ),
    )
    op.create_index(
        "ix_pending_file_deletions_document_id", "pending_file_deletions", ["document_id"]
    )
    op.create_index("ix_document_purge_scope_row", "document_purge_scope", ["table_name", "row_id"])
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(
            "CREATE FUNCTION scoped_document_delete() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NOT EXISTS (SELECT 1 FROM document_purge_scope WHERE table_name=TG_ARGV[0] AND row_id=to_jsonb(OLD)->>TG_ARGV[1]) THEN RAISE EXCEPTION 'history is append-only outside scoped document deletion'; END IF; RETURN OLD; END $$"
        )
    for table, pg_trigger, sqlite_trigger, parent, field in GUARDS:
        if dialect == "postgresql":
            op.execute(f"DROP TRIGGER {pg_trigger} ON {table}")
            function = (
                "reject_artifact_mutation"
                if table.startswith("artifact_")
                else "relation_identity_fn"
                if table == "relation_proposals"
                else table + "_immutable_fn"
            )
            # Preserve the original UPDATE guard unchanged.
            op.execute(
                f"CREATE TRIGGER {pg_trigger} BEFORE UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION {function}()"
            )
            op.execute(
                f"CREATE TRIGGER {table}_scoped_delete BEFORE DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION scoped_document_delete('{parent}','{field}')"
            )
        elif dialect == "sqlite":
            op.execute(f"DROP TRIGGER {sqlite_trigger}")
            op.execute(
                f"CREATE TRIGGER {sqlite_trigger} BEFORE DELETE ON {table} WHEN NOT EXISTS (SELECT 1 FROM document_purge_scope WHERE table_name='{parent}' AND row_id=OLD.{field}) BEGIN SELECT RAISE(ABORT, 'history is append-only outside scoped document deletion'); END"
            )
    if dialect == "postgresql":
        op.execute(
            "CREATE FUNCTION reject_deleted_document_id() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF EXISTS (SELECT 1 FROM document_deletions WHERE document_id=NEW.id) THEN RAISE EXCEPTION 'deleted document ID cannot be reused'; END IF; RETURN NEW; END $$"
        )
        op.execute(
            "CREATE TRIGGER deleted_document_id BEFORE INSERT ON documents FOR EACH ROW EXECUTE FUNCTION reject_deleted_document_id()"
        )
    elif dialect == "sqlite":
        op.execute(
            "CREATE TRIGGER deleted_document_id BEFORE INSERT ON documents WHEN EXISTS (SELECT 1 FROM document_deletions WHERE document_id=NEW.id) BEGIN SELECT RAISE(ABORT, 'deleted document ID cannot be reused'); END"
        )


def downgrade():
    raise RuntimeError(
        "Document deletion downgrade is disabled; restore a verified backup explicitly"
    )
