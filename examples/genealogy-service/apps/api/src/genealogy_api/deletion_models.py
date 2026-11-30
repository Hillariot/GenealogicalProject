"""Durable deletion receipt and exact pending blob cleanup; no source payloads."""

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from genealogy_api.models import Base, Created


class DocumentDeletion(Created, Base):
    __tablename__ = "document_deletions"
    __table_args__ = (
        CheckConstraint("visibility IN ('shared', 'private')", name="visibility"),
        CheckConstraint("visibility <> 'private' OR owner_id IS NOT NULL", name="private_owner"),
    )
    visibility: Mapped[str] = mapped_column(String(10), default="shared", server_default="shared")
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    document_id: Mapped[str] = mapped_column(Text, primary_key=True)
    actor_id: Mapped[str] = mapped_column(Text)


class DocumentPurgeScope(Base):
    # Exists only inside the deleting transaction, then removed before commit.
    __tablename__ = "document_purge_scope"
    __table_args__ = (Index("ix_document_purge_scope_row", "table_name", "row_id"),)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("document_deletions.document_id", ondelete="RESTRICT"), primary_key=True
    )
    table_name: Mapped[str] = mapped_column(Text, primary_key=True)
    row_id: Mapped[str] = mapped_column(Text, primary_key=True)


class PendingFileDeletion(Base):
    __tablename__ = "pending_file_deletions"
    __table_args__ = (
        CheckConstraint("kind IN ('original','result')", name="kind"),
        CheckConstraint("size_bytes >= 0", name="size_nonnegative"),
    )
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    storage_key: Mapped[str] = mapped_column(Text, primary_key=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("document_deletions.document_id", ondelete="RESTRICT"), index=True
    )
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    mime_type: Mapped[str] = mapped_column(String(255))
