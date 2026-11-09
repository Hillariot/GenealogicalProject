"""Append-only field corrections in the existing artifact ledger; never merge persons."""

import copy
import hashlib
import json

from sqlalchemy import func, select

from genealogy_api.models import ArtifactVersion, Document, User
from genealogy_api.repositories.queue import QueueRepository
from genealogy_api.schemas.structured import (
    StructuredCorrectionList,
    StructuredCorrectionRead,
    StructuredReview,
)
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.results import stable_id

KIND = "structured_correction"


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


class StructuredReviewService:
    def __init__(self, results):
        self.results = results
        self.database = results.database

    async def head(self, session, page_id, kinds):
        return await session.scalar(
            select(ArtifactVersion)
            .where(ArtifactVersion.page_id == page_id, ArtifactVersion.artifact_kind.in_(kinds))
            .order_by(ArtifactVersion.created_at.desc(), ArtifactVersion.id)
            .limit(1)
        )

    async def rows(self, session, page_id):
        return list(
            await session.scalars(
                select(ArtifactVersion)
                .where(ArtifactVersion.page_id == page_id, ArtifactVersion.artifact_kind == KIND)
                .order_by(ArtifactVersion.created_at, ArtifactVersion.id)
            )
        )

    async def project(self, session, base, file, payload):
        rows = await self.rows(session, base.page_id)
        text = await self.head(session, base.page_id, ["recognition", "correction"])
        mentions = copy.deepcopy(payload["data"]["mentions"])
        facts = copy.deepcopy(payload["data"]["facts"])
        mids = {item["id"]: item for item in mentions}
        fids = {item["id"]: item for item in facts}
        active = []
        field_corrections = {}
        previous = 0
        for row in rows:
            if row.parent_version_id != base.id:
                previous += 1
                continue
            _, _, saved = await self.results._load(session, row.id, base.document_id)
            data = saved["data"]
            request = data["request"]
            if request["operation"] == "mention_name":
                mids[request["target_id"]]["name"] = request["value"]
                field_corrections["mention:" + request["target_id"]] = row.id
            elif request["operation"] == "fact_value":
                target = fids[request["target_id"]]
                target["value"] = request["value"]
                target["revision"] += 1
                field_corrections["fact:" + request["target_id"]] = row.id
            else:
                fact = copy.deepcopy(data["new_fact"])
                facts.append(fact)
                fids[fact["id"]] = fact
                field_corrections["fact:" + fact["id"]] = row.id
            active.append(row.id)
        return StructuredReview(
            revision=digest(
                [base.id, file.sha256, text.id if text else None, [row.id for row in rows]]
            ),
            base_sha256=file.sha256,
            field_corrections=field_corrections,
            effective_mentions=mentions,
            effective_facts=facts,
            applied_correction_ids=active,
            previous_correction_count=previous,
            needs_recalculation=bool(rows),
        )

    async def dto(self, session, row, current_id):
        _, _, payload = await self.results._load(session, row.id, row.document_id)
        data = payload["data"]
        request = data["request"]
        return StructuredCorrectionRead(
            id=row.id,
            document_id=row.document_id,
            page_id=row.page_id,
            artifact_version_id=row.parent_version_id,
            author_id=row.author_id,
            created_at=row.created_at,
            operation=request["operation"],
            target_id=request["target_id"],
            predicate=data.get("predicate"),
            value=request["value"],
            previous_value=data["previous_value"],
            source_refs=data["source_refs"],
            reason=request["reason"],
            active=row.parent_version_id == current_id,
        )

    async def history(self, document_id, limit, offset, page_id=None):
        async with self.database.transaction() as session:
            if await session.get(Document, document_id) is None:
                raise ServiceError(404, "Document not found")
            query = select(ArtifactVersion).where(
                ArtifactVersion.document_id == document_id, ArtifactVersion.artifact_kind == KIND
            )
            if page_id is not None:
                query = query.where(ArtifactVersion.page_id == page_id)
            total = await session.scalar(select(func.count()).select_from(query.subquery()))
            rows = list(
                await session.scalars(
                    query.order_by(ArtifactVersion.created_at.desc(), ArtifactVersion.id)
                    .limit(limit)
                    .offset(offset)
                )
            )
            heads = {}
            items = []
            for row in rows:
                if row.page_id not in heads:
                    head = await self.head(session, row.page_id, ["extraction"])
                    heads[row.page_id] = head.id if head else None
                items.append(await self.dto(session, row, heads[row.page_id]))
            return StructuredCorrectionList(items=items, total=total, limit=limit, offset=offset)

    async def correct(self, document_id, body, author_id):
        async with self.database.transaction() as session:
            if await QueueRepository(session).lock_document(document_id) is None:
                raise ServiceError(404, "Document not found")
            user = await session.get(User, author_id)
            if user is None or not user.is_active or user.role != "researcher":
                raise ServiceError(403, "Active researcher required")
            version_id = stable_id(document_id, KIND, body.correction_id)
            existing = await session.get(ArtifactVersion, version_id)
            if existing is not None:
                _, _, old = await self.results._load(session, version_id, document_id)
                if (
                    old["data"]["request"] != body.model_dump(mode="json")
                    or existing.author_id != author_id
                ):
                    raise ServiceError(409, "Correction id already has different content or author")
                head = await self.head(session, existing.page_id, ["extraction"])
                return await self.dto(session, existing, head.id if head else None)
            base, file, payload = await self.results._load(
                session, body.artifact_version_id, document_id
            )
            if base.artifact_kind != "extraction" or base.page_id is None:
                raise ServiceError(409, "Base is not a page extraction")
            head = await self.head(session, base.page_id, ["extraction"])
            review = await self.project(session, base, file, payload)
            if (
                head.id != base.id
                or file.sha256 != body.based_on_sha256
                or review.revision != body.expected_revision
            ):
                raise ServiceError(
                    409, "Structured revision changed; reload without losing your draft"
                )
            collection = (
                review.effective_facts
                if body.operation == "fact_value"
                else review.effective_mentions
            )
            target = next((item for item in collection if item["id"] == body.target_id), None)
            if target is None:
                raise ServiceError(404, "Target does not belong to this extraction page")
            refs = copy.deepcopy(target["source_refs"])
            source_id = payload["source_snapshot"]["id"]
            if not refs or any(
                ref["document_id"] != document_id
                or ref["page_id"] != base.page_id
                or ref["source_id"] != source_id
                for ref in refs
            ):
                raise ServiceError(409, "Target provenance does not match the page source")
            previous = (
                target["name"]
                if body.operation == "mention_name"
                else target["value"]
                if body.operation == "fact_value"
                else None
            )
            predicate = target["predicate"] if body.operation == "fact_value" else body.predicate
            data = {
                "request": body.model_dump(mode="json"),
                "previous_value": previous,
                "source_refs": refs,
                "predicate": predicate,
            }
            if body.operation == "add_fact":
                data["new_fact"] = {
                    "id": stable_id(version_id, "fact"),
                    "subject_id": target["id"],
                    "subject_kind": "mention",
                    "predicate": body.predicate,
                    "value": body.value.model_dump(mode="json"),
                    "source_refs": refs,
                    "confidence": 0.0,
                    "basis": body.reason or "Manual source review; not automatically inferred",
                    "status": "proposed",
                    "contradicts_ids": [],
                    "depends_on_ids": [],
                    "revision": 1,
                }
            saved = {
                "schema_version": "1.0",
                "stage": KIND,
                "document_id": document_id,
                "page_id": base.page_id,
                "artifact_version_id": version_id,
                "input_version_id": base.id,
                "data": data,
            }
            row = await self.results._record(
                session,
                version_id,
                document_id,
                base.page_id,
                KIND,
                saved,
                parent_id=base.id,
                author_id=user.id,
            )
            return await self.dto(session, row, base.id)
