"""Authenticated read-only bridge to the existing archive search engine."""

from genealogy_ocr.api import PageOutcome
from genealogy_search import (
    IndexEvidenceError,
    SearchBudgetExceeded,
    StaleSearchCursor,
    backend_combined_search,
    backend_fulltext_search,
)
from genealogy_search.models import VerifiedRegion
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from genealogy_api.models import Document, MatchingMention
from genealogy_api.schemas.archive_search import (
    ArchiveSearchHit,
    ArchiveSearchResponse,
    MatchReviewNavigation,
)
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.results import ResultService, stable_id


class ArchiveSearchService:
    def __init__(self, database, settings):
        self.database = database
        self.results = ResultService(database, settings)
        self.engine = backend_combined_search(self.results)

    async def words(self, body):
        """Expose the existing verified prefix engine without a new ranking algorithm."""
        try:
            return await backend_fulltext_search(self.results).search(
                body.search_query(), prefix=True, cursor=body.cursor
            )
        except (StaleSearchCursor, IndexEvidenceError) as exc:
            raise ServiceError(409, "Search snapshot changed; restart without cursor") from exc
        except ValueError as exc:
            raise ServiceError(422, "Invalid prefix search criteria or cursor") from exc
        except (NotImplementedError, DBAPIError) as exc:
            raise ServiceError(503, "Archive search temporarily unavailable") from exc

    async def references(self, query):
        # The request database scopes both these IDs and search candidates.
        # Do not treat a misspelled explicit resource ID as an empty archive.
        groups = (
            (Document.id, {c.value for c in query.sources if c.field == "document_id"}, "Document"),
            (
                Document.source_id,
                {c.value for c in query.sources if c.field == "source_id"},
                "Source",
            ),
            (MatchingMention.id, {c.mention_id for c in query.relatives}, "Relative mention"),
        )
        if not any(values for _, values, _ in groups):
            return
        async with self.database.transaction() as session:
            if session.bind.dialect.name == "postgresql":
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await session.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            for column, values, label in groups:
                if values:
                    found = set(await session.scalars(select(column).where(column.in_(values))))
                    if values - found:
                        raise ServiceError(404, f"{label} not found")

    async def coordinates(self, result):
        """Use only an exact, unique native fragment from the cited immutable OCR.

        Never carry geometry from a parent OCR onto corrected text. A snippet that
        spans fragments has no single verified rectangle and keeps region=null.
        """
        regions = {}
        quotes = {}
        for item in result.items:
            quotes.setdefault(item.evidence.input_version_id, set()).add(item.evidence.quote)
        async with self.database.transaction() as session:
            if session.bind.dialect.name == "postgresql":
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await session.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            for hit in result.items:
                h = hit.evidence
                key = h.input_version_id
                if key in regions:
                    continue
                version, _, payload = await self.results._load(session, key, h.document_id)
                regions[key] = ()
                if version.artifact_kind != "recognition":
                    continue
                image = payload["data"]["source"].get("image", {})
                if not (image.get("width") and image.get("height")):
                    continue  # Legacy OCR without original-image dimensions.
                outcome = PageOutcome.model_validate(payload["data"])
                original = outcome.to_ocr_page_result()
                if original.recognized_text is None:
                    continue
                values = []
                for fragment in original.fragments:
                    if not (fragment.fragment_id and fragment.bbox and fragment.text):
                        continue
                    if fragment.text not in quotes[key]:
                        continue
                    if original.recognized_text.count(fragment.text) != 1:
                        continue
                    start = original.recognized_text.index(fragment.text)
                    values.append(
                        VerifiedRegion(
                            fragment_id=fragment.fragment_id,
                            input_version_id=key,
                            text_sha256=h.text_sha256,
                            start=start,
                            end=start + len(fragment.text),
                            quote=fragment.text,
                            bbox=fragment.bbox,
                            image_width=image["width"],
                            image_height=image["height"],
                        )
                    )
                regions[key] = tuple(values)
        return regions

    async def search(self, body):
        query = body.search_query()
        try:
            await self.references(query)
            try:
                result = await self.engine.search(query, cursor=body.cursor)
                regions = await self.coordinates(result) if result.items else {}
            except ServiceError as exc:
                if exc.status_code == 404:
                    raise ServiceError(
                        409, "Indexed evidence no longer resolves to its cited document"
                    ) from exc
                raise
            items = []
            for item in result.items:
                hit = item.evidence
                region = next(
                    (
                        r
                        for r in regions.get(hit.input_version_id, ())
                        if (r.start, r.end, r.quote) == (hit.start, hit.end, hit.quote)
                    ),
                    None,
                )
                if region:
                    hit = type(hit).model_validate({**hit.model_dump(), "region": region})
                if not hit.mention_id:
                    review = MatchReviewNavigation(
                        state="ocr_only",
                        explanation="OCR text is not a PersonMention or an identity claim. Review the cited document; C-01 pair decisions need two real mentions.",
                    )
                else:
                    review = MatchReviewNavigation(
                        state="mention_pair_review" if hit.current else "stale_evidence",
                        mention_url=f"/api/v1/mentions/{hit.mention_id}",
                        matches_url=hit.review_matches_url,
                        explanation="Open existing C-01 pairs, load the current revision and submit confirm/reject there. Search criteria are not a second person; search creates no proposal. Stale pairs require explicit refresh.",
                    )
                items.append(
                    ArchiveSearchHit(
                        **item.model_dump(exclude={"evidence"}),
                        evidence=hit,
                        hit_id=stable_id(
                            "archive-hit",
                            hit.source_id,
                            hit.document_id,
                            hit.page_id,
                            hit.input_version_id,
                            hit.extraction_version_id,
                            hit.mention_id,
                            hit.start,
                            hit.end,
                        ),
                        document_url=f"/documents/{hit.document_id}",
                        document_api_url=f"/api/v1/documents/{hit.document_id}",
                        extraction_url=(
                            f"/api/v1/documents/{hit.document_id}/results/{hit.extraction_version_id}"
                            if hit.extraction_version_id
                            else None
                        ),
                        match_review=review,
                    )
                )
            response = ArchiveSearchResponse(
                **result.model_dump(exclude={"items"}),
                items=tuple(items),
                has_more=result.next_cursor is not None,
                parameters=query,
            )
            if len(response.model_dump_json().encode()) > 2_000_000:
                raise SearchBudgetExceeded("API response budget exceeded")
            return response
        except StaleSearchCursor as exc:
            raise ServiceError(
                409, "Search snapshot or query changed; restart without cursor"
            ) from exc
        except (IndexEvidenceError, ValidationError) as exc:
            raise ServiceError(
                409, "Search evidence differs from the index; explicit repair is required"
            ) from exc
        except SearchBudgetExceeded as exc:
            raise ServiceError(422, "Search budget exceeded; narrow the query") from exc
        except ValueError as exc:
            raise ServiceError(422, "Invalid search cursor or criteria") from exc
        except NotImplementedError as exc:
            raise ServiceError(
                503, "Archive search requires migrated PostgreSQL C-03 indexes"
            ) from exc
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) in {"57014", "42P01", "42703"}:
                raise ServiceError(503, "Archive search temporarily unavailable") from exc
            raise
