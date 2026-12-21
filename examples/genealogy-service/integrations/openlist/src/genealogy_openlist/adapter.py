"""Read-only orchestration of B-04.2, B-04.3 and B-04.4; no database dependency."""

import asyncio

from pydantic import ValidationError

from .backend_models import (
    AdapterFailure,
    BackendAdapterConfig,
    BackendSearchResult,
    ExcludedPage,
    ExternalPersonCandidate,
)
from .contracts import OpenListAdapter, OpenListAdapterError
from .extraction import OpenListRecordExtractor
from .models import OpenListError, OpenListRecord, OpenListRecordRequest
from .person_models import PersonSearchConfig, PersonSearchRequest
from .person_search import OpenListPersonSearch
from .refinement import refine

STOP_CODES = {"rate_limited", "maxlag", "forbidden", "unavailable", "timeout"}


def invalid(message):
    return OpenListAdapterError(OpenListError(code="invalid_response", message=message))


class OpenListBackendAdapter:
    """Caller owns the provider lifecycle. Search returns proposals, never persisted entities."""

    def __init__(
        self, provider: OpenListAdapter, *, config=None, search_config=None, extractor=None
    ):
        self.provider = provider
        self.config = BackendAdapterConfig.model_validate(
            (config or BackendAdapterConfig()).model_dump()
        )
        self.search_config = PersonSearchConfig.model_validate(
            (search_config or PersonSearchConfig()).model_dump()
        )
        self.extractor = extractor or OpenListRecordExtractor()

    async def _read(self, request):
        try:
            record = OpenListRecord.model_validate(
                (await self.provider.get_record(request)).model_dump()
            )
        except (ValidationError, AttributeError, TypeError):
            raise invalid("Provider returned an invalid external record") from None
        if request.page_id is not None and record.source.page_id != request.page_id:
            raise invalid("Record belongs to a different external page")
        if request.revision_id is not None and record.revision_id != request.revision_id:
            raise invalid("Record belongs to a different external revision")
        if request.snapshot_id is not None and (
            not record.provenance_details
            or not record.provenance_details.snapshot
            or record.provenance_details.snapshot.snapshot_id != request.snapshot_id
        ):
            raise invalid("Record belongs to a different archive snapshot")
        return record

    def _extract(self, record):
        try:
            return self.extractor.extract(record)
        except (ValidationError, ValueError):
            raise invalid(
                "External content cannot be represented by the extraction contract"
            ) from None

    async def get_record(self, request: OpenListRecordRequest):
        request = OpenListRecordRequest.model_validate(request.model_dump())
        try:
            async with asyncio.timeout(self.config.operation_timeout_seconds):
                return self._extract(await self._read(request))
        except TimeoutError:
            raise OpenListAdapterError(
                OpenListError(
                    code="timeout", message="Adapter record operation timed out", retryable=True
                )
            ) from None

    async def search(self, request: PersonSearchRequest) -> BackendSearchResult:
        request = PersonSearchRequest.model_validate(request.model_dump())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.config.operation_timeout_seconds
        search_config = PersonSearchConfig.model_validate(
            self.search_config.model_dump()
            | {
                "operation_timeout_seconds": min(
                    self.search_config.operation_timeout_seconds,
                    self.config.operation_timeout_seconds,
                )
            }
        )
        service = OpenListPersonSearch(self.provider, search_config)
        # Invalid/unsupported requests raise before I/O; upstream failures are structured results.
        retrieved = await service.search(request, allow_partial=True)
        errors, excluded, items, pending = [], [], [], []
        limitations = list(retrieved.limitations)
        truncated = retrieved.truncated
        record_calls = 0
        if retrieved.error:
            errors.append(AdapterFailure(stage="retrieval", error=retrieved.error))
            pending.extend(retrieved.items)
            limitations.append("Retrieval failed; remaining source reads were stopped")
        else:
            for i, candidate in enumerate(retrieved.items):
                if record_calls >= self.config.max_record_calls:
                    pending.extend(retrieved.items[i:])
                    truncated = True
                    limitations.append(
                        "Content-call budget reached; ranking covers only parsed candidates"
                    )
                    break
                stage = "content"
                try:
                    if loop.time() >= deadline:
                        raise TimeoutError
                    record_calls += 1
                    async with asyncio.timeout_at(deadline):
                        record = await self._read(
                            OpenListRecordRequest(
                                page_id=candidate.source.page_id,
                                revision_id=candidate.revision_id,
                                snapshot_id=candidate.snapshot_id,
                            )
                        )
                    stage = "extraction"
                    extraction = self._extract(record)
                    if extraction.classification != "person":
                        excluded.append(
                            ExcludedPage(
                                source=record.source,
                                classification=extraction.classification,
                                issues=extraction.issues,
                            )
                        )
                        if extraction.classification != "not_person":
                            truncated = True
                            limitations.append(
                                "Some pages have unsupported, ambiguous or malformed subjects"
                            )
                        continue
                    stage = "refinement"
                    relevance = refine(extraction, retrieved.plan, search_config)
                    if loop.time() >= deadline:
                        raise TimeoutError
                    items.append(
                        ExternalPersonCandidate(
                            extraction=extraction,
                            relevance=relevance,
                            retrieved_by=candidate.retrieved_by,
                        )
                    )
                except TimeoutError:
                    errors.append(
                        AdapterFailure(
                            stage=stage,
                            source=candidate.source,
                            error=OpenListError(
                                code="timeout",
                                message="Adapter search deadline reached",
                                retryable=True,
                            ),
                        )
                    )
                    pending.extend(retrieved.items[i:])
                    truncated = True
                    break
                except (ValidationError, ValueError):
                    errors.append(
                        AdapterFailure(
                            stage=stage,
                            source=candidate.source,
                            error=OpenListError(
                                code="invalid_response",
                                message="External record could not be processed",
                            ),
                        )
                    )
                    pending.append(candidate)
                    truncated = True
                except OpenListAdapterError as exc:
                    errors.append(
                        AdapterFailure(stage=stage, source=candidate.source, error=exc.error)
                    )
                    truncated = True
                    pending.append(candidate)
                    if exc.error.code in STOP_CODES:
                        pending.extend(retrieved.items[i + 1 :])
                        limitations.append(
                            "Upstream restriction or outage; remaining source reads stopped"
                        )
                        break
        items.sort(key=lambda item: (-item.relevance.score, item.source.source_id))
        target = request.criteria.limit
        if len(items) > target:
            truncated = True
            limitations.append("Output limit reached after ranking the parsed pool")
        items = items[:target]
        status = (
            "failed"
            if errors and not (items or pending or excluded)
            else "partial"
            if truncated or errors
            else "complete"
        )
        limitations.append(
            "Scores rank only this bounded retrieved pool; all identities require researcher review"
        )
        return BackendSearchResult(
            plan=retrieved.plan,
            items=tuple(items),
            status=status,
            errors=tuple(errors),
            pending=tuple(pending),
            excluded=tuple(excluded),
            search_calls=retrieved.search_calls,
            record_calls=record_calls,
            truncated=truncated,
            limitations=tuple(dict.fromkeys(limitations)),
        )
