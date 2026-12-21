"""Request-local document access over the existing database and search adapters.

HTTP services must receive Request.state.database, never the unrestricted process
database. Each transaction uses its own Session and SQL predicates, including
counts, subqueries, aliases, loader queries and pagination. Workers/operator CLIs
use the process database explicitly; no principal is stored in global state.
"""

import re
from contextlib import asynccontextmanager

from sqlalchemy import and_, bindparam, event, func, or_, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import with_loader_criteria
from sqlalchemy.sql.elements import TextClause

from genealogy_api import models as m
from genealogy_api.deletion_models import DocumentDeletion, PendingFileDeletion


class DocumentPolicy:
    def __init__(self, user_id, dialect):
        self.user_id = user_id
        actor = bindparam("_document_acl_user", value=user_id)
        docs = m.Document.__table__
        pages = m.DocumentPage.__table__
        mentions = m.MatchingMention.__table__
        records = m.MatchingRecord.__table__
        matches = m.MatchProposal.__table__
        revisions = m.RelationRevision.__table__
        relations = m.RelationProposal.__table__
        runs = m.RelationRun.__table__
        deleted = DocumentDeletion.__table__

        def owned(table):
            return or_(table.c.visibility == "shared", table.c.owner_id == actor)

        self.documents = select(docs.c.id).where(owned(docs))
        self.pages = select(pages.c.id).where(pages.c.document_id.in_(self.documents))
        self.mentions = select(mentions.c.id).where(mentions.c.page_id.in_(self.pages))
        self.records = select(records.c.id).where(records.c.document_id.in_(self.documents))
        self.matches = select(matches.c.id).where(
            matches.c.left_mention_id.in_(self.mentions),
            matches.c.right_mention_id.in_(self.mentions),
        )

        # Runs contain complete immutable manifests, even evidence for endpoints
        # other than a displayed edge. Never disclose a partially hidden manifest.
        run = runs.alias("acl_run")
        manifest_pages = (
            func.json_each(run.c.manifest, "$.pages")
            if dialect == "sqlite"
            else func.json_each(run.c.manifest["pages"])
        ).table_valued("key", "value")
        hidden_input = (
            select(manifest_pages.c.key)
            .where(~manifest_pages.c.key.in_(self.pages))
            .correlate(run)
            .exists()
        )
        self.runs = select(run.c.id).where(
            or_(run.c.document_id.is_(None), run.c.document_id.in_(self.documents)), ~hidden_input
        )
        revision = revisions.alias("acl_revision")
        hidden_revision = (
            select(revision.c.id)
            .where(revision.c.proposal_id == relations.c.id, ~revision.c.run_id.in_(self.runs))
            .correlate(relations)
            .exists()
        )

        def visible_endpoint(endpoint):
            if dialect != "sqlite":
                return endpoint.in_(self.mentions)
            # Two independent IN lists make SQLite probe the composite index
            # for every pair of readable mentions. Check only actual endpoints.
            return self.mentions.where(mentions.c.id == endpoint).correlate(relations).exists()

        self.relations = select(relations.c.id).where(
            visible_endpoint(relations.c.subject_id),
            visible_endpoint(relations.c.object_id),
            ~hidden_revision,
        )
        self.revisions = select(revisions.c.id).where(
            revisions.c.proposal_id.in_(self.relations), revisions.c.run_id.in_(self.runs)
        )
        tombstones = select(deleted.c.document_id).where(owned(deleted))
        reviews = m.OpenListReview.__table__
        # NULL is only for legacy audits whose source was already deleted before
        # ownership existed. New reviews always snapshot their source document ID.
        review_access = or_(
            reviews.c.document_id.is_(None),
            reviews.c.document_id.in_(self.documents),
            reviews.c.document_id.in_(tombstones),
        )
        self.reviews = select(reviews.c.id).where(review_access)
        # Correlated PK probes preserve the blocking-key lookup plan.
        # An IN-list of every readable record makes SQLite start with a
        # corpus scan before applying the selective matching-key condition.
        record_visible = (
            select(docs.c.id)
            .where(docs.c.id == m.MatchingRecord.document_id, owned(docs))
            .correlate_except(docs)
            .exists()
        )
        key_record = records.alias("acl_key_record")
        key_visible = (
            select(key_record.c.id)
            .join(docs, docs.c.id == key_record.c.document_id)
            .where(key_record.c.id == m.MatchingKey.record_id, owned(docs))
            .correlate_except(key_record, docs)
            .exists()
        )
        self.rules = {
            m.NLPCacheEntry: and_(
                m.NLPCacheEntry.document_id.in_(self.documents), m.NLPCacheEntry.user_id == actor
            ),
            m.Document: owned(docs),
            m.DocumentPage: m.DocumentPage.document_id.in_(self.documents),
            m.ArchiveReference: m.ArchiveReference.document_id.in_(self.documents),
            m.ArtifactVersion: m.ArtifactVersion.document_id.in_(self.documents),
            m.ProcessingJob: m.ProcessingJob.document_id.in_(self.documents),
            m.ProcessingJobAttempt: m.ProcessingJobAttempt.document_id.in_(self.documents),
            m.ArtifactPayload: m.ArtifactPayload.artifact_version_id.in_(
                select(m.ArtifactVersion.__table__.c.id).where(
                    m.ArtifactVersion.__table__.c.document_id.in_(self.documents)
                )
            ),
            m.JobOutbox: m.JobOutbox.attempt_id.in_(
                select(m.ProcessingJobAttempt.__table__.c.id).where(
                    m.ProcessingJobAttempt.__table__.c.document_id.in_(self.documents)
                )
            ),
            m.MatchingMention: m.MatchingMention.page_id.in_(self.pages),
            m.MatchingPage: m.MatchingPage.page_id.in_(self.pages),
            m.MatchingRecord: record_visible,
            m.MatchingKey: key_visible,
            m.MatchProposal: and_(
                m.MatchProposal.left_mention_id.in_(self.mentions),
                m.MatchProposal.right_mention_id.in_(self.mentions),
            ),
            m.MatchRevision: m.MatchRevision.proposal_id.in_(self.matches),
            m.MatchDecision: m.MatchDecision.proposal_id.in_(self.matches),
            m.RelationProposal: m.RelationProposal.id.in_(self.relations),
            m.RelationRevision: and_(
                m.RelationRevision.proposal_id.in_(self.relations),
                m.RelationRevision.run_id.in_(self.runs),
            ),
            m.RelationRun: m.RelationRun.id.in_(self.runs),
            m.RelationEvidence: m.RelationEvidence.revision_id.in_(self.revisions),
            m.RelationDependency: m.RelationDependency.revision_id.in_(self.revisions),
            m.RelationDecision: m.RelationDecision.proposal_id.in_(self.relations),
            m.SearchPageIndex: m.SearchPageIndex.document_id.in_(self.documents),
            m.SearchTextChunk: m.SearchTextChunk.page_id.in_(self.pages),
            m.SearchMentionIndex: m.SearchMentionIndex.page_id.in_(self.pages),
            m.OpenListReview: review_access,
            m.OpenListImport: m.OpenListImport.review_id.in_(self.reviews),
            DocumentDeletion: owned(deleted),
            PendingFileDeletion: PendingFileDeletion.document_id.in_(tombstones),
        }
        self.options = [
            with_loader_criteria(model, criterion, include_aliases=True)
            for model, criterion in self.rules.items()
        ]
        self.dialect = (
            postgresql.dialect(paramstyle="named")
            if dialect == "postgresql"
            else sqlite.dialect(paramstyle="named")
        )

    def scope_sql(self, statement):
        """Scope raw C-03 search sources before WHERE/ORDER BY/LIMIT.

        Only relational FROM/JOIN tokens are replaced; bound user/query values
        never enter SQL text. The generated subqueries are Core expressions and
        are not recursively rewritten. Unsupported sensitive SQL fails closed.
        """
        sql = statement.text
        if not re.match(r"\s*(SELECT|WITH)\b", sql, re.I):
            return statement
        by_table = {model.__tablename__: model for model in self.rules}
        names = "|".join(sorted(by_table, key=len, reverse=True))
        pattern = re.compile(r"\b(FROM|JOIN)\s+(" + names + r")\b", re.I)
        parameters = {}
        replaced = set()
        keywords = {
            "WHERE",
            "ON",
            "ORDER",
            "GROUP",
            "LIMIT",
            "OFFSET",
            "JOIN",
            "LEFT",
            "RIGHT",
            "INNER",
            "OUTER",
            "FULL",
            "CROSS",
            "UNION",
            "HAVING",
        }

        def source(match):
            name = match.group(2).lower()
            model = by_table[name]
            compiled = (
                select(model.__table__).where(self.rules[model]).compile(dialect=self.dialect)
            )
            parameters.update(compiled.params)
            tail = sql[match.end() :].lstrip()
            token = re.match(r"(?:AS\s+)?([A-Za-z_][A-Za-z0-9_]*)", tail, re.I)
            has_alias = token and token.group(1).upper() not in keywords
            replaced.add(name)
            return match.group(1) + " (" + str(compiled) + ")" + ("" if has_alias else " " + name)

        scoped = pattern.sub(source, sql)
        # Current raw adapters use unquoted names. New/unsupported statement
        # shapes must be explicitly reviewed rather than silently bypassing ACLs.
        for name in by_table:
            if re.search(r"\b" + name + r"\b", sql, re.I) and name not in replaced:
                raise RuntimeError("Unsupported raw document query; use the scoped ORM")
        if not replaced:
            return statement
        return text(scoped).bindparams(**parameters)

    def execute(self, state):
        if isinstance(state.statement, TextClause):
            state.statement = self.scope_sql(state.statement)
        elif state.is_select or state.is_update or state.is_delete:
            state.statement = state.statement.options(*self.options)


class AccessibleDatabase:
    """A principal-specific view; it neither changes nor owns the process engine."""

    def __init__(self, database, user_id):
        self.database = database
        self.engine = database.engine
        self.user_id = user_id
        self.policy = DocumentPolicy(user_id, self.engine.dialect.name)

    @asynccontextmanager
    async def transaction(self):
        async with self.database.transaction() as session:
            listener = self.policy.execute
            event.listen(session.sync_session, "do_orm_execute", listener)
            try:
                yield session
            finally:
                event.remove(session.sync_session, "do_orm_execute", listener)
