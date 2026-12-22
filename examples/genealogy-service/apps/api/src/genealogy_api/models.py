"""Platform metadata, immutable artifact provenance and C-owned review ledgers."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Identity:
    # Strings accept existing contract IDs such as doc-1; defaults do not depend on names.
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=lambda: "id_" + uuid4().hex)


class Created:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class User(Identity, Created, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'researcher')", name="role"),
        CheckConstraint("length(login) > 0", name="login_nonempty"),
    )
    login: Mapped[str] = mapped_column(String(255), unique=True)
    role: Mapped[str] = mapped_column(String(20), default="viewer", server_default="viewer")
    # Existing null hashes remain unable to sign in until explicitly provisioned by CLI.
    password_hash: Mapped[str | None] = mapped_column(Text, deferred=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


class AuthSession(Created, Base):
    __tablename__ = "auth_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    credential_digest: Mapped[str] = mapped_column(String(64))


class LoginThrottle(Base):
    __tablename__ = "login_throttles"
    peer_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    requests: Mapped[int] = mapped_column(Integer)


class Document(Identity, Created, Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('newspaper', 'metric_book', 'revision_list', 'other')", name="kind"
        ),
        CheckConstraint("visibility IN ('shared', 'private')", name="visibility"),
        CheckConstraint("visibility <> 'private' OR owner_id IS NOT NULL", name="private_owner"),
        Index("ix_documents_visibility_created", "visibility", "created_at", "id"),
        Index("ix_documents_owner_created", "owner_id", "created_at", "id"),
    )
    visibility: Mapped[str] = mapped_column(String(10), default="shared", server_default="shared")
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(30), index=True)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    # External Source identifier from the existing contract, not an invented Source table.
    source_id: Mapped[str | None] = mapped_column(Text, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(),
    )
    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="document", order_by="DocumentPage.page_number", lazy="raise"
    )
    archive_reference: Mapped["ArchiveReference | None"] = relationship(
        back_populates="document", uselist=False, lazy="raise"
    )


_sha_remainder = "sha256"
for _char in "0123456789abcdef":
    _sha_remainder = f"replace({_sha_remainder}, '{_char}', '')"


class StoredFile(Identity, Created, Base):
    __tablename__ = "stored_files"
    __table_args__ = (
        CheckConstraint("size_bytes >= 0", name="size_nonnegative"),
        CheckConstraint(f"length({_sha_remainder}) = 0", name="sha256_hex"),
        CheckConstraint("length(sha256) = 64", name="sha256_length"),
        CheckConstraint("length(storage_key) > 0", name="key_nonempty"),
        CheckConstraint("length(mime_type) > 0", name="mime_nonempty"),
    )
    storage_key: Mapped[str] = mapped_column(Text, unique=True)
    mime_type: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), index=True)


class ArchiveReference(Identity, Base):
    __tablename__ = "archive_references"
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="RESTRICT"), unique=True
    )
    repository: Mapped[str | None] = mapped_column(Text)
    fond: Mapped[str | None] = mapped_column(Text)
    inventory: Mapped[str | None] = mapped_column(Text)
    file: Mapped[str | None] = mapped_column(Text)
    sheets: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    document: Mapped[Document] = relationship(back_populates="archive_reference", lazy="raise")


class DocumentPage(Identity, Base):
    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint("document_id", "page_number"),
        UniqueConstraint("document_id", "id"),
        CheckConstraint("page_number >= 1", name="page_positive"),
    )
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="RESTRICT"))
    page_number: Mapped[int] = mapped_column(Integer)
    original_file_id: Mapped[str] = mapped_column(
        ForeignKey("stored_files.id", ondelete="RESTRICT"), index=True
    )
    pdf_file_id: Mapped[str | None] = mapped_column(ForeignKey("stored_files.id"), index=True)
    archive_sheet: Mapped[str | None] = mapped_column(Text)
    scan_number: Mapped[str | None] = mapped_column(Text)
    document: Mapped[Document] = relationship(back_populates="pages", lazy="raise")
    original_file: Mapped[StoredFile] = relationship(lazy="raise", foreign_keys=[original_file_id])


class SemanticUnit(Base):
    __tablename__ = "semantic_units"
    job_id: Mapped[str] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    fingerprint: Mapped[str] = mapped_column(Text, primary_key=True)
    unit: Mapped[str] = mapped_column(Text, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)


class SemanticAdmission(Base):
    __tablename__ = "semantic_admission"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    state: Mapped[dict] = mapped_column(JSON)


class ProcessingJob(Identity, Created, Base):
    __tablename__ = "processing_jobs"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('recognition', 'extraction', 'genealogy', 'integration')", name="kind"
        ),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="status"),
        CheckConstraint("length(stage) > 0", name="stage_nonempty"),
        CheckConstraint(
            "(status = 'queued' AND started_at IS NULL AND finished_at IS NULL) OR (status = 'running' AND started_at IS NOT NULL AND finished_at IS NULL) OR (status IN ('completed', 'failed') AND started_at IS NOT NULL AND finished_at IS NOT NULL)",
            name="lifecycle",
        ),
        CheckConstraint("started_at IS NULL OR started_at >= created_at", name="start_order"),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="finish_order"),
        CheckConstraint(
            "(status = 'failed' AND error IS NOT NULL AND length(error) > 0) OR (status <> 'failed' AND error IS NULL)",
            name="error_status",
        ),
        ForeignKeyConstraint(
            ["document_id", "ocr_page_id"],
            ["document_pages.document_id", "document_pages.id"],
            ondelete="RESTRICT",
        ),
        Index("ix_processing_jobs_status_created", "status", "created_at"),
    )
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    stage: Mapped[str] = mapped_column(String(100), default="pending", server_default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    reuse_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    input_version_ids: Mapped[list[str] | None] = mapped_column(JSON)
    ocr_page_id: Mapped[str | None] = mapped_column(Text)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    semantic_progress: Mapped[dict | None] = mapped_column(JSON)
    relationship_progress: Mapped[dict | None] = mapped_column(JSON)
    lease_token: Mapped[str | None] = mapped_column(String(32))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rerun_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    attempts: Mapped[list["ProcessingJobAttempt"]] = relationship(
        back_populates="job", order_by="ProcessingJobAttempt.attempt_number", lazy="raise"
    )


class ProcessingJobAttempt(Identity, Created, Base):
    __tablename__ = "processing_job_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt_number"),
        UniqueConstraint("document_id", "id"),
        ForeignKeyConstraint(
            ["document_id", "job_id"],
            ["processing_jobs.document_id", "processing_jobs.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("attempt_number >= 1", name="attempt_positive"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="status"),
        CheckConstraint("length(stage) > 0", name="stage_nonempty"),
        CheckConstraint(
            "(status = 'queued' AND started_at IS NULL AND finished_at IS NULL) OR (status = 'running' AND started_at IS NOT NULL AND finished_at IS NULL) OR (status IN ('completed', 'failed') AND started_at IS NOT NULL AND finished_at IS NOT NULL)",
            name="lifecycle",
        ),
        CheckConstraint("started_at IS NULL OR started_at >= created_at", name="start_order"),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="finish_order"),
        CheckConstraint(
            "(status = 'failed' AND error IS NOT NULL AND length(error) > 0) OR (status <> 'failed' AND error IS NULL)",
            name="error_status",
        ),
    )
    document_id: Mapped[str] = mapped_column(Text)
    job_id: Mapped[str] = mapped_column(Text)
    attempt_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    stage: Mapped[str] = mapped_column(String(100), default="pending", server_default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    failure_code: Mapped[str | None] = mapped_column(String(64))
    job: Mapped[ProcessingJob] = relationship(back_populates="attempts", lazy="raise")


# Needed by the composite FK so an attempt cannot refer to another document's job.
ProcessingJob.__table__.append_constraint(UniqueConstraint("document_id", "id"))


class ArtifactVersion(Identity, Created, Base):
    """Versioned blob references only. Payload schemas and correction APIs belong to B/C."""

    __tablename__ = "artifact_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "id"),
        ForeignKeyConstraint(
            ["document_id", "page_id"],
            ["document_pages.document_id", "document_pages.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["document_id", "attempt_id"],
            ["processing_job_attempts.document_id", "processing_job_attempts.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["document_id", "parent_version_id"],
            ["artifact_versions.document_id", "artifact_versions.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("origin IN ('automatic', 'researcher')", name="origin"),
        CheckConstraint(
            "(origin = 'automatic' AND attempt_id IS NOT NULL AND author_id IS NULL) OR (origin = 'researcher' AND author_id IS NOT NULL AND (parent_version_id IS NOT NULL OR (artifact_kind = 'source_text' AND page_id IS NOT NULL AND attempt_id IS NULL)))",
            name="provenance",
        ),
        CheckConstraint(
            "parent_version_id IS NULL OR parent_version_id <> id", name="not_self_parent"
        ),
        CheckConstraint("length(artifact_kind) > 0", name="kind_nonempty"),
    )
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="RESTRICT"), index=True
    )
    page_id: Mapped[str | None] = mapped_column(Text, index=True)
    attempt_id: Mapped[str | None] = mapped_column(Text, index=True)
    file_id: Mapped[str] = mapped_column(
        ForeignKey("stored_files.id", ondelete="RESTRICT"), unique=True
    )
    artifact_kind: Mapped[str] = mapped_column(String(100))
    origin: Mapped[str] = mapped_column(String(20))
    parent_version_id: Mapped[str | None] = mapped_column(Text, index=True)
    author_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )


Index(
    "uq_processing_jobs_active_document",
    ProcessingJob.document_id,
    unique=True,
    postgresql_where=text("status IN ('queued', 'running')"),
    sqlite_where=text("status IN ('queued', 'running')"),
)


class JobOutbox(Identity, Created, Base):
    __tablename__ = "job_outbox"
    __table_args__ = (
        CheckConstraint("publication_count >= 0", name="publication_nonnegative"),
        Index("ix_job_outbox_due", "consumed_at", "next_publish_at"),
    )
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("processing_job_attempts.id", ondelete="RESTRICT"), unique=True
    )
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
    next_publish_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
    publication_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))


class ArtifactPayload(Base):
    """Append-only structured JSON mirror, referenced by the existing provenance ledger."""

    __tablename__ = "artifact_payloads"
    artifact_version_id: Mapped[str] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="RESTRICT"), primary_key=True
    )
    payload: Mapped[dict] = mapped_column(JSON)


Index(
    "uq_artifact_automatic_page_kind",
    ArtifactVersion.attempt_id,
    ArtifactVersion.page_id,
    ArtifactVersion.artifact_kind,
    unique=True,
    postgresql_where=text("origin = 'automatic' AND page_id IS NOT NULL"),
    sqlite_where=text("origin = 'automatic' AND page_id IS NOT NULL"),
)


class MatchingMention(Base):
    """Stable occurrence card, without assigning or inferring a Person."""

    __tablename__ = "matching_mentions"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    page_id: Mapped[str] = mapped_column(
        ForeignKey("document_pages.id", ondelete="RESTRICT"), index=True
    )


class MatchingPage(Base):
    __tablename__ = "matching_pages"
    page_id: Mapped[str] = mapped_column(
        ForeignKey("document_pages.id", ondelete="RESTRICT"), primary_key=True
    )
    extraction_id: Mapped[str | None] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="RESTRICT")
    )
    text_id: Mapped[str | None] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="RESTRICT")
    )


class MatchingRecord(Base):
    __tablename__ = "matching_records"
    __table_args__ = (
        UniqueConstraint("extraction_id", "mention_id"),
        ForeignKeyConstraint(
            ["document_id", "page_id"],
            ["document_pages.document_id", "document_pages.id"],
            ondelete="RESTRICT",
        ),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    mention_id: Mapped[str] = mapped_column(
        ForeignKey("matching_mentions.id", ondelete="RESTRICT"), index=True
    )
    document_id: Mapped[str] = mapped_column(Text)
    page_id: Mapped[str] = mapped_column(Text, index=True)
    extraction_id: Mapped[str] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="RESTRICT"), index=True
    )
    text_id: Mapped[str] = mapped_column(ForeignKey("artifact_versions.id", ondelete="RESTRICT"))
    source_signature: Mapped[str] = mapped_column(Text)
    prepared: Mapped[dict] = mapped_column(JSON)


class MatchingKey(Base):
    __tablename__ = "matching_keys"
    __table_args__ = (Index("ix_matching_keys_lookup", "kind", "value", "record_id"),)
    record_id: Mapped[str] = mapped_column(
        ForeignKey("matching_records.id", ondelete="RESTRICT"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, primary_key=True)


class MatchProposal(Identity, Created, Base):
    __tablename__ = "match_proposals"
    __table_args__ = (
        UniqueConstraint("left_mention_id", "right_mention_id"),
        CheckConstraint("left_mention_id < right_mention_id", name="canonical_pair"),
        CheckConstraint("status IN ('proposed','confirmed','rejected')", name="status"),
    )
    left_mention_id: Mapped[str] = mapped_column(
        ForeignKey("matching_mentions.id", ondelete="RESTRICT"), index=True
    )
    right_mention_id: Mapped[str] = mapped_column(
        ForeignKey("matching_mentions.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[str] = mapped_column(Text, default="proposed", server_default="proposed")


class MatchRevision(Identity, Created, Base):
    __tablename__ = "match_revisions"
    __table_args__ = (
        UniqueConstraint("proposal_id", "revision"),
        UniqueConstraint("proposal_id", "fingerprint"),
        UniqueConstraint("proposal_id", "id"),
        CheckConstraint("score >= 0 AND score <= 100", name="score"),
    )
    proposal_id: Mapped[str] = mapped_column(
        ForeignKey("match_proposals.id", ondelete="RESTRICT"), index=True
    )
    revision: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(Text)
    left_record_id: Mapped[str] = mapped_column(
        ForeignKey("matching_records.id", ondelete="RESTRICT")
    )
    right_record_id: Mapped[str] = mapped_column(
        ForeignKey("matching_records.id", ondelete="RESTRICT")
    )
    score: Mapped[float] = mapped_column(Float)
    result: Mapped[dict] = mapped_column(JSON)


class MatchDecision(Identity, Created, Base):
    __tablename__ = "match_decisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["proposal_id", "revision_id"],
            ["match_revisions.proposal_id", "match_revisions.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("action IN ('confirm','reject')", name="action"),
        CheckConstraint(
            "previous_status IN ('proposed','confirmed','rejected')", name="previous_status"
        ),
    )
    proposal_id: Mapped[str] = mapped_column(
        ForeignKey("match_proposals.id", ondelete="RESTRICT"), index=True
    )
    revision_id: Mapped[str] = mapped_column(Text)
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    action: Mapped[str] = mapped_column(Text)
    previous_status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)


class OpenListReview(Identity, Created, Base):
    """An external comparison decision, independent of genealogy and import records."""

    __tablename__ = "openlist_reviews"
    __table_args__ = (
        UniqueConstraint("mention_id", "external_page_id", "sequence"),
        CheckConstraint("status IN ('confirmed','rejected','undecided')", name="status"),
        CheckConstraint("sequence > 0 AND external_page_id > 0 AND revision_id > 0", name="ids"),
        Index("ix_openlist_reviews_mention_history", "mention_id", "created_at", "id"),
    )
    # Snapshot the source document ID without an FK: audit survives document deletion.
    document_id: Mapped[str | None] = mapped_column(Text, index=True)
    # Snapshot local IDs so normal document deletion can preserve the audit trail.
    mention_id: Mapped[str] = mapped_column(Text)
    local_record_id: Mapped[str] = mapped_column(Text)
    external_page_id: Mapped[int] = mapped_column(BigInteger)
    source_id: Mapped[str] = mapped_column(Text)
    source_title: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text)
    revision_id: Mapped[int] = mapped_column(BigInteger)
    snapshot_id: Mapped[str | None] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reviewer_login: Mapped[str] = mapped_column(Text)
    sequence: Mapped[int] = mapped_column(Integer)
    previous_id: Mapped[str | None] = mapped_column(
        ForeignKey("openlist_reviews.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(Text)


class OpenListImport(Created, Base):
    """Idempotent receipt for an explicit Open List evidence import."""

    __tablename__ = "openlist_imports"
    __table_args__ = (
        Index("ix_openlist_imports_mention_history", "mention_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    mention_id: Mapped[str] = mapped_column(Text)
    review_id: Mapped[str] = mapped_column(ForeignKey("openlist_reviews.id", ondelete="RESTRICT"))
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    request_sha256: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)


Index(
    "ix_artifact_matching_head",
    ArtifactVersion.page_id,
    ArtifactVersion.artifact_kind,
    ArtifactVersion.created_at,
    ArtifactVersion.id,
)


class RelationProposal(Identity, Created, Base):
    """Stable mention edge. Only decision state is mutable; provenance is immutable."""

    __tablename__ = "relation_proposals"
    __table_args__ = (
        UniqueConstraint("subject_id", "object_id", "kind", "event_key", "origin"),
        CheckConstraint("subject_id <> object_id", name="different_mentions"),
        CheckConstraint("kind IN ('parent','adoptive_parent','spouse','sibling')", name="kind"),
        CheckConstraint(
            "kind NOT IN ('spouse','sibling') OR subject_id < object_id", name="canonical_pair"
        ),
        CheckConstraint("status IN ('proposed','confirmed','rejected')", name="status"),
        CheckConstraint("decision_version >= 0", name="decision_version"),
        CheckConstraint(
            "(origin = 'automatic' AND author_id IS NULL) OR (origin = 'manual' AND author_id IS NOT NULL)",
            name="origin",
        ),
    )
    subject_id: Mapped[str] = mapped_column(
        ForeignKey("matching_mentions.id", ondelete="RESTRICT"), index=True
    )
    object_id: Mapped[str] = mapped_column(
        ForeignKey("matching_mentions.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(Text)
    event_key: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text)
    author_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(Text, default="proposed", server_default="proposed")
    decision_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class RelationRun(Identity, Created, Base):
    """Immutable exact bounded input manifest, including a zero-proposal analysis."""

    __tablename__ = "relation_runs"
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("documents.id", ondelete="RESTRICT"), index=True
    )
    fingerprint: Mapped[str] = mapped_column(Text, unique=True)
    context_sha256: Mapped[str] = mapped_column(Text)
    config_version: Mapped[str] = mapped_column(Text)
    manifest: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)
    attempt_id: Mapped[str | None] = mapped_column(
        ForeignKey("processing_job_attempts.id", ondelete="RESTRICT")
    )


class RelationRevision(Identity, Created, Base):
    __tablename__ = "relation_revisions"
    __table_args__ = (
        UniqueConstraint("proposal_id", "revision"),
        UniqueConstraint("proposal_id", "fingerprint"),
        UniqueConstraint("proposal_id", "id"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 100)", name="confidence"
        ),
    )
    proposal_id: Mapped[str] = mapped_column(
        ForeignKey("relation_proposals.id", ondelete="RESTRICT"), index=True
    )
    run_id: Mapped[str] = mapped_column(ForeignKey("relation_runs.id", ondelete="RESTRICT"))
    revision: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    result: Mapped[dict] = mapped_column(JSON)


class RelationDependency(Base):
    """Indexed source dependency; exact snapshot remains in the immutable run manifest."""

    __tablename__ = "relation_dependencies"
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("relation_revisions.id", ondelete="RESTRICT"), primary_key=True
    )
    page_id: Mapped[str] = mapped_column(
        ForeignKey("document_pages.id", ondelete="RESTRICT"), primary_key=True
    )
    extraction_id: Mapped[str] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="RESTRICT")
    )
    text_id: Mapped[str] = mapped_column(ForeignKey("artifact_versions.id", ondelete="RESTRICT"))
    fingerprint: Mapped[str] = mapped_column(Text)
    __table_args__ = (Index("ix_relation_dependencies_page", "page_id", "revision_id"),)


class RelationEvidence(Base):
    __tablename__ = "relation_evidence"
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("relation_revisions.id", ondelete="RESTRICT"), primary_key=True
    )
    evidence_id: Mapped[str] = mapped_column(Text, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)


class RelationDecision(Identity, Created, Base):
    __tablename__ = "relation_decisions"
    __table_args__ = (
        UniqueConstraint("proposal_id", "decision_version"),
        UniqueConstraint("reviewer_id", "request_id"),
        ForeignKeyConstraint(
            ["proposal_id", "revision_id"],
            ["relation_revisions.proposal_id", "relation_revisions.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("action IN ('confirm','reject')", name="action"),
        CheckConstraint(
            "previous_status IN ('proposed','confirmed','rejected')", name="previous_status"
        ),
        CheckConstraint("decision_version >= 1", name="decision_version_positive"),
    )
    proposal_id: Mapped[str] = mapped_column(
        ForeignKey("relation_proposals.id", ondelete="RESTRICT"), index=True
    )
    revision_id: Mapped[str] = mapped_column(Text)
    decision_version: Mapped[int] = mapped_column(Integer)
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    request_id: Mapped[str] = mapped_column(Text)
    request_sha256: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    previous_status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)


class SearchPageIndex(Base):
    """Disposable current projection. ArtifactVersion remains the source of truth."""

    __tablename__ = "search_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "page_id"],
            ["document_pages.document_id", "document_pages.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("state IN ('current','stale','failed','no_text')", name="state"),
        Index("ix_search_pages_state_page", "state", "page_id"),
    )
    page_id: Mapped[str] = mapped_column(Text, primary_key=True)
    document_id: Mapped[str] = mapped_column(Text, index=True)
    source_id: Mapped[str | None] = mapped_column(Text, index=True)
    text_id: Mapped[str | None] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="RESTRICT")
    )
    extraction_id: Mapped[str | None] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="RESTRICT")
    )
    correction_ids: Mapped[list] = mapped_column(JSON)
    fingerprint: Mapped[str] = mapped_column(String(64))
    current: Mapped[bool] = mapped_column(Boolean)
    state: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    source_metadata: Mapped[dict] = mapped_column(JSON)
    indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class SearchTextChunk(Base):
    __tablename__ = "search_text_chunks"
    __table_args__ = (
        CheckConstraint(
            "ordinal >= 0 AND start >= 0 AND finish > start AND length(original_text) <= 16384",
            name="bounds",
        ),
        Index("ix_search_text_chunks_vector", "search_vector", postgresql_using="gin"),
    )
    page_id: Mapped[str] = mapped_column(
        ForeignKey("search_pages.page_id", ondelete="RESTRICT"), primary_key=True
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    start: Mapped[int] = mapped_column(Integer)
    finish: Mapped[int] = mapped_column(Integer)
    original_text: Mapped[str] = mapped_column(Text)
    normalized_text: Mapped[str] = mapped_column(Text)
    search_vector: Mapped[str | None] = mapped_column(TSVECTOR().with_variant(Text(), "sqlite"))


class SearchMentionIndex(Base):
    __tablename__ = "search_mentions"
    __table_args__ = (
        Index("ix_search_mentions_name", "normalized_name"),
        Index("ix_search_mentions_vector", "search_vector", postgresql_using="gin"),
    )
    page_id: Mapped[str] = mapped_column(
        ForeignKey("search_pages.page_id", ondelete="RESTRICT"), primary_key=True
    )
    mention_id: Mapped[str] = mapped_column(Text, primary_key=True)
    original_name: Mapped[str | None] = mapped_column(Text)
    effective_name: Mapped[str | None] = mapped_column(Text)
    normalized_name: Mapped[str] = mapped_column(Text)
    surname: Mapped[str | None] = mapped_column(Text)
    given_name: Mapped[str | None] = mapped_column(Text)
    patronymic: Mapped[str | None] = mapped_column(Text)
    facts: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    search_vector: Mapped[str | None] = mapped_column(TSVECTOR().with_variant(Text(), "sqlite"))


class SearchBackfill(Identity, Created, Base):
    __tablename__ = "search_backfills"
    cursor: Mapped[str] = mapped_column(Text)
    high_watermark: Mapped[str] = mapped_column(Text)
    completed: Mapped[bool] = mapped_column(Boolean)
    scanned: Mapped[int] = mapped_column(Integer)
    changed: Mapped[int] = mapped_column(Integer)
    failed: Mapped[int] = mapped_column(Integer)


# Register deletion bookkeeping in the same metadata without changing genealogy models.
from genealogy_api import deletion_models as deletion_models  # noqa: E402


class NLPCacheEntry(Base):
    """Private bounded response cache; deletion is transactional with its document."""

    __tablename__ = "nlp_response_cache"
    __table_args__ = (CheckConstraint("size_bytes >= 0", name="size_nonnegative"),)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    cache_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    size_bytes: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
