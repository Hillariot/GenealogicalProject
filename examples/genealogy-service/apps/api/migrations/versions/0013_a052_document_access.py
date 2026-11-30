"""Add document ownership without changing the visibility of existing data.

Open List audits retain a source document ID after deletion. A deletion receipt
retains its ACL, so replay and external evidence cannot disclose a private source.
"""

import sqlalchemy as sa
from alembic import op

revision = "0013_a052_document_access"
down_revision = "0012_openlist_imports"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("documents", "document_deletions"):
        if op.get_context().dialect.name == "sqlite":
            # Additive DDL preserves referenced rows, indexes and existing triggers.
            op.execute(
                f"ALTER TABLE {table} ADD COLUMN owner_id TEXT "
                f"CONSTRAINT fk_{table}_owner_id_users REFERENCES users(id)"
            )
            op.execute(
                f"ALTER TABLE {table} ADD COLUMN visibility VARCHAR(10) NOT NULL DEFAULT 'shared' "
                f"CONSTRAINT ck_{table}_visibility CHECK (visibility IN ('shared','private')) "
                f"CONSTRAINT ck_{table}_private_owner CHECK (visibility <> 'private' OR owner_id IS NOT NULL)"
            )
        else:
            op.add_column(table, sa.Column("owner_id", sa.Text(), nullable=True))
            op.create_foreign_key(
                f"fk_{table}_owner_id_users",
                table,
                "users",
                ["owner_id"],
                ["id"],
            )
            op.add_column(
                table,
                sa.Column("visibility", sa.String(10), nullable=False, server_default="shared"),
            )
            op.create_check_constraint(
                op.f(f"ck_{table}_visibility"), table, "visibility IN ('shared','private')"
            )
            op.create_check_constraint(
                op.f(f"ck_{table}_private_owner"),
                table,
                "visibility <> 'private' OR owner_id IS NOT NULL",
            )
    op.create_index(
        "ix_documents_visibility_created", "documents", ["visibility", "created_at", "id"]
    )
    op.create_index("ix_documents_owner_created", "documents", ["owner_id", "created_at", "id"])
    op.add_column("openlist_reviews", sa.Column("document_id", sa.Text(), nullable=True))
    # Orphaned legacy audits stay shared: private documents did not exist before this revision.
    op.execute(
        "UPDATE openlist_reviews SET document_id = "
        "(SELECT r.document_id FROM matching_records r WHERE r.id=openlist_reviews.local_record_id)"
    )
    op.create_index("ix_openlist_reviews_document_id", "openlist_reviews", ["document_id"])


def downgrade():
    raise RuntimeError("Document privacy downgrade is disabled; restore a verified backup")
