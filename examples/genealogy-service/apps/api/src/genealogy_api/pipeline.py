"""OCR -> page-local extraction -> existing relationships. Tree construction stays pending."""

import asyncio
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic

from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import (
    QwenClient,
    QwenContextExceeded,
    QwenGenerationLimit,
    QwenInvalidOutput,
    QwenUnavailable,
    qwen_client,
)
from genealogy_extraction.qwen_extraction import EXTRACTOR, PARTIAL_NOTICE, QwenExtractor
from genealogy_extraction.records import link_continuations
from genealogy_extraction.review_runtime import ReviewBudget, page_budget, review_weights
from genealogy_extraction.semantic_resume import ContinueSemantic, SemanticExhausted
from genealogy_ocr.api import OCRService, PageOutcome, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.local import LocalStorage
from genealogy_ocr.result import project_page
from genealogy_ocr.service import failed as failed_ocr
from PIL import Image
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from genealogy_api.models import ProcessingJob, ProcessingJobAttempt
from genealogy_api.ocr_process import run_process
from genealogy_api.processing import (
    HandlerResult,
    LeaseLost,
    PermanentProcessingError,
    TransientProcessingError,
)
from genealogy_api.remote_ocr import node_token, recognize_remote_page, remote_profile
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.services.results import (
    current_extraction,
    current_text_version,
    stable_id,
    text_of,
)

logger = logging.getLogger(__name__)


def extraction_input(payload, page_number, *, include_structure=False):
    """Corrections have new offsets; never reuse geometry from an older OCR version."""
    text = text_of(payload)
    fragments = []
    structure = None
    if payload["stage"] == "recognition" and text is not None:
        page = project_page(PageOutcome.model_validate(payload["data"]), page_number, None)
        fragments, structure = page.fragments, page.structure
    return (text, fragments, structure) if include_structure else (text, fragments)


def extraction_provider(settings):
    from genealogy_extraction.review_runtime import ReviewCache

    client = qwen_client(settings.qwen)
    if isinstance(getattr(client, "review_cache", None), ReviewCache):
        client.review_cache.clear()
    if settings.nlp_extraction_mode == "hybrid":
        from genealogy_extraction.hybrid import AdaptiveHybridExtractor, HybridReuseSettings

        provider = AdaptiveHybridExtractor(
            client,
            max_reviews=settings.hybrid_max_reviews,
            min_batch_chars=settings.hybrid_min_batch_chars,
            min_batch_units=settings.hybrid_min_batch_units,
            # Reuse needs an authenticated owner and a complete document snapshot.
            # Backend integration deliberately never reads experimental reuse env vars.
            reuse=HybridReuseSettings(),
        )
        provider.review_cache = ReviewCache(0)
        return provider
    if settings.nlp_extraction_mode == "semantic":
        from genealogy_extraction.semantic import SemanticExtractor

        if settings.qwen.semantic_version == "3.3.6":
            from genealogy_extraction.v336.semantic import SemanticExtractor as FrozenExtractor

            provider = FrozenExtractor(client)
        else:
            provider = SemanticExtractor(client)
    else:
        provider = QwenExtractor(client)
    provider.review_cache = ReviewCache(0)
    return provider


def hybrid_signature(settings):
    return (
        "Hybrid NLP v3.2 (03dbd27); "
        f"reviews={settings.hybrid_max_reviews}; "
        f"batch_chars={settings.hybrid_min_batch_chars}; "
        f"batch_units={settings.hybrid_min_batch_units}"
    )


def automatic_relationship_input(result):
    from genealogy_extraction.semantic import MODE

    return result.extractor != EXTRACTOR or MODE in result.limitations


def incomplete_extraction(result):
    return any(r.status != "completed" for r in result.reviews) or any(
        limitation.startswith(PARTIAL_NOTICE) for limitation in result.limitations
    )


def compatible_extraction(data, settings):
    from genealogy_extraction.compatibility import (
        PRE_42,
        SEMANTIC_PREVIOUS_IMPLEMENTATIONS,
        processing_fingerprint,
    )

    fingerprints = {processing_fingerprint(settings)}
    if settings.nlp_extraction_mode == "semantic" and settings.qwen.semantic_version in {
        "4.0",
        "4.1",
    }:
        fingerprints.update(processing_fingerprint(settings, version) for version in PRE_42)
    if settings.nlp_extraction_mode == "semantic" and settings.qwen.semantic_version == "3.3.6":
        fingerprints.add(processing_fingerprint(settings, SEMANTIC_PREVIOUS_IMPLEMENTATIONS[0]))
        fingerprints.add(processing_fingerprint(settings, SEMANTIC_PREVIOUS_IMPLEMENTATIONS[1]))
    elif settings.nlp_extraction_mode == "semantic" and settings.qwen.semantic_version == "3.3.8":
        fingerprints.update(
            processing_fingerprint(settings, version)
            for version in SEMANTIC_PREVIOUS_IMPLEMENTATIONS
        )
    if not any(
        f"NLP fingerprint: {value}" in data.get("limitations", []) for value in fingerprints
    ):
        return False
    markers = [s for s in data.get("limitations", []) if s.startswith("Hybrid NLP v3.2")]
    return (
        markers == [hybrid_signature(settings)]
        if settings.nlp_extraction_mode == "hybrid"
        else not markers
    )


def continuation_marker(previous):
    """Reuse a continuation only under the exact same preceding evidence."""
    import hashlib
    import json

    from genealogy_extraction.compatibility import semantic_result

    data = semantic_result(previous.model_dump(mode="json")) if previous else None
    if data:
        # The previous page's evidence already includes its own resolved links.
        data["limitations"] = [
            x for x in data["limitations"] if not x.startswith("NLP continuation parent:")
        ]
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "NLP continuation parent: " + hashlib.sha256(raw.encode()).hexdigest()


def compatible_continuation(data, previous):
    return not any(record["continued"] for record in data.get("records", [])) or (
        continuation_marker(previous) in data.get("limitations", [])
    )


class CancellableNLPClient:
    """Stop subsequent model calls when the awaiting page/job has been cancelled.

    The client checks cancellation between preflight phases and HTTP body
    chunks. A silent socket still relies on the transport timeout. Late
    results are discarded and can never publish artifacts from this thread.
    """

    def __init__(self, client, cancelled):
        self.client = client
        self.settings = client.settings
        self.cancelled = cancelled

    def complete_review(self, *args, **kwargs):
        self.check_cancelled()
        original = kwargs["reserve"]

        def reserve():
            self.check_cancelled()
            original()

        if hasattr(self.client, "complete_review"):
            result = self.client.complete_review(
                *args, **{**kwargs, "reserve": reserve, "cancelled": self.check_cancelled}
            )
        else:
            reserve()
            result = self.complete(*args)
        self.check_cancelled()
        return result

    def check_cancelled(self):
        if self.cancelled.is_set():
            raise TimeoutError("NLP page cancelled")

    def complete(self, *args, **kwargs):
        if self.cancelled.is_set():
            raise TimeoutError("NLP page cancelled")
        if isinstance(self.client, QwenClient):
            kwargs["cancelled"] = self.check_cancelled
        result = self.client.complete(*args, **kwargs)
        if self.cancelled.is_set():
            raise TimeoutError("NLP page cancelled")
        return result


async def bounded_extract_page(
    request,
    previous,
    settings,
    review_budget=None,
    reuse_page=None,
    resume_from=None,
    semantic_store=None,
):
    from genealogy_extraction.compatibility import processing_fingerprint

    processing_fingerprint(settings)
    cancelled = Event()
    started = monotonic()
    outcome = "interrupted"
    checkpoint = None

    def save_checkpoint(result):
        nonlocal checkpoint
        if not cancelled.is_set():
            checkpoint = result

    options = (
        {"checkpoint_observer": save_checkpoint}
        if settings.nlp_extraction_mode == "semantic"
        else {}
    )
    if semantic_store:
        options = {"semantic_store": semantic_store}
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                extract_page,
                request,
                previous,
                settings=settings,
                cancelled=cancelled,
                review_budget=review_budget,
                reuse_page=reuse_page,
                resume_from=resume_from,
                **options,
            ),
            timeout=settings.nlp_page_timeout_seconds,
        )
        outcome = "completed"
        return result
    except TimeoutError:
        cancelled.set()
        if reuse_page is not None:
            reuse_page.cancelled.set()
        if semantic_store and semantic_store.key:
            raise ContinueSemantic() from None
        if checkpoint is None:
            outcome = "TimeoutError"
            raise
        outcome = "checkpoint"
        checkpoint.limitations.append("Semantic page checkpoint: timeout")
        return checkpoint
    except BaseException as exc:
        outcome = type(exc).__name__
        if reuse_page is not None:
            reuse_page.cancelled.set()
        raise
    finally:
        cancelled.set()
        if semantic_store:
            semantic_store.enabled = False
            if outcome != "completed":
                try:
                    await semantic_store.close()
                except Exception as error:
                    # Preserve cancellation. The next admission rechecks the
                    # durable job lease independently of this event loop.
                    logger.warning("Semantic cleanup deferred (%s)", type(error).__name__)
        logger.info("NLP page elapsed=%.3fs outcome=%s", monotonic() - started, outcome)


def extract_page(
    request,
    previous=None,
    *,
    settings,
    cancelled=None,
    review_budget=None,
    reuse_page=None,
    resume_from=None,
    checkpoint_observer=None,
    semantic_store=None,
):
    provider = extraction_provider(settings)
    if semantic_store:
        provider.semantic_store = semantic_store
    if checkpoint_observer:
        provider.checkpoint_observer = lambda result: checkpoint_observer(
            finalize_extraction(request, previous, settings, result)
        )
    if cancelled is not None and isinstance(provider, QwenExtractor):
        provider.client = CancellableNLPClient(provider.client, cancelled)
    provider.review_budget = review_budget
    if resume_from is not None:
        if not compatible_extraction(resume_from.model_dump(mode="json"), settings):
            raise QwenInvalidOutput("NLP checkpoint settings differ")
        provider.resume_from = resume_from
    try:
        if reuse_page is None:
            result = provider.extract(request)
        else:
            from genealogy_api.reuse_session import extract_reusing

            result = extract_reusing(provider, request, reuse_page)
    finally:
        from genealogy_extraction.review_runtime import ReviewCache

        if isinstance(getattr(provider, "review_cache", None), ReviewCache):
            provider.review_cache.clear()
    return finalize_extraction(request, previous, settings, result)


def finalize_extraction(request, previous, settings, result):
    if settings.nlp_extraction_mode == "hybrid":
        result.limitations.append(hybrid_signature(settings))
    from genealogy_extraction.compatibility import processing_fingerprint

    result.limitations.append(f"NLP fingerprint: {processing_fingerprint(settings)}")
    if result.diagnostics is not None:
        result.diagnostics.model_revision = settings.nlp_model_revision
    if any(record.continued for record in result.records):
        result.limitations.append(continuation_marker(previous))
    # Revalidate the entire DTO before continuation linking or persistence.
    result = ExtractionResult.model_validate(result.model_dump(mode="json"))
    if result.request != request:
        raise QwenInvalidOutput("Extraction response differs from the frozen request")
    return link_continuations([previous, result])[-1] if previous else result


async def recognize_page(args, work, settings, page, catalog):
    if settings.ocr_node_url:
        return await recognize_remote_page(settings, page, work)

    started = monotonic()
    try:
        exit_code = await run_process(args, work, settings.ocr_page_timeout_seconds)
    except TimeoutError:
        code = "timeout"
    except OSError:
        code = "OCR_PROCESS_FAILED"
    else:
        if exit_code not in {0, 2}:
            code = "OCR_PROCESS_FAILED"
        else:
            output = work / "out/result.json"
            try:
                if output.stat().st_size <= settings.max_result_bytes:
                    outcome = PageOutcome.model_validate_json(output.read_bytes())
                    if outcome.request == page and exit_code == (
                        0 if outcome.status == "completed" else 2
                    ):
                        return outcome
            except (OSError, ValueError):
                pass
            code = "OCR_INVALID_OUTPUT"

    profile = Profile.model_validate(catalog[page.model])

    def record_failure(sample, root, config, weights):
        return failed_ocr(
            sample, profile, code, "OCR process did not return a usable page", monotonic() - started
        )

    return OCRService(
        work, settings.ocr_weights_root, {page.model: profile}, executor=record_failure
    ).recognize_page(page)


async def process(context):
    cycle_start = monotonic()
    if context.kind == "genealogy":
        from genealogy_api.relationship_pipeline import process as relationships

        return await relationships(context)
    if context.kind not in {"recognition", "extraction", "integration"}:
        raise PermanentProcessingError("C is not implemented")
    results = context.results
    settings = results.settings
    async with results.database.transaction() as session:
        document = await DocumentRepository(session).get(context.document_id)
        job = await session.get(ProcessingJob, context.job_id)
        if settings.nlp_extraction_mode == "semantic":
            progress = job.semantic_progress or {}
            pinned = progress.get("engine", "3.3.8")
            if pinned in {"4.0", "4.1", "4.2", "4.3"}:
                from genealogy_extraction.semantic_v4 import CONTRACT

                # Explicit 4.1 jobs predate the API contract marker. The journal
                # still has to match their original implementation and plan.
                contract = progress.get("engine_contract")
                legacy_41 = (
                    pinned == "4.1" and not progress.get("engine_pinned") and contract is None
                )
                if (
                    not legacy_41
                    and contract != CONTRACT
                    and (contract or progress.get("key") or progress.get("cycles"))
                ):
                    raise PermanentProcessingError("Resume with the original Semantic V4 contract")
            settings = settings.model_copy(
                update={
                    "qwen": settings.qwen.for_semantic_job(
                        pinned, pinned=bool(progress.get("engine_pinned"))
                    )
                }
            )
        frozen = list(job.input_version_ids or [])
        ocr_only = context.kind == "recognition"
        source_id = document.source_id
        kind = document.kind
        title = document.title
        archive = document.archive_reference
        archive_description = {
            k: getattr(archive, k, None)
            for k in ["repository", "fond", "inventory", "file", "sheets", "description"]
        }
        pages = {p.id: p.page_number for p in document.pages}
        image_ids = {p.id for p in document.pages if p.original_file.mime_type.startswith("image/")}
        prior_failure = await session.scalar(
            select(ProcessingJobAttempt.failure_code)
            .where(
                ProcessingJobAttempt.job_id == job.id, ProcessingJobAttempt.id != context.attempt_id
            )
            .order_by(ProcessingJobAttempt.attempt_number.desc())
            .limit(1)
        )
        resume_relationships = (
            settings.auto_relationship_inference
            and context.kind in {"integration", "extraction"}
            and (
                (job.relationship_progress or {}).get("scope") == "document"
                or prior_failure in {"RELATIONSHIPS_PARTIAL", "RELATIONSHIPS_CANCELLED"}
            )
            and set(context.page_ids) == set(pages)
        )
    if resume_relationships:
        # A relationship-only redelivery uses current published NLP artifacts. A
        # changed or incomplete input falls back to the existing extraction path.
        available = True
        async with results.database.transaction() as session:
            for page_id in context.page_ids:
                version = await current_text_version(session, page_id)
                extraction = (
                    await current_extraction(session, page_id, version.id) if version else None
                )
                if (
                    not extraction
                    or extraction.parent_version_id != version.id
                    or (frozen and version.id not in frozen)
                ):
                    available = False
                    break
                _, _, payload = await results._load(session, extraction.id, context.document_id)
                saved = ExtractionResult.model_validate(payload["data"])
                if (
                    not compatible_extraction(payload["data"], settings)
                    or incomplete_extraction(saved)
                    or not automatic_relationship_input(saved)
                ):
                    available = False
                    break
        if available:
            from genealogy_api.relationship_pipeline import process as relationships

            return await relationships(context)
    image_pages = [page_id for page_id in context.page_ids if page_id in image_ids]
    if kind == "other" and image_pages and context.kind != "extraction":
        raise PermanentProcessingError("Unsupported document type")
    texts = {}
    failed = partial = False
    ocr_errors = set()
    if context.kind == "extraction":
        async with results.database.transaction() as session:
            for id in frozen:
                version, _, payload = await results._load(session, id, context.document_id)
                text, fragments, structure = extraction_input(
                    payload, pages[version.page_id], include_structure=True
                )
                texts[version.page_id] = (id, text, fragments, structure)
        if set(texts) != set(context.page_ids):
            raise PermanentProcessingError("Incomplete frozen inputs")
    else:
        async with results.database.transaction() as session:
            for page_id in context.page_ids:
                if page_id in image_ids:
                    continue
                version = await current_text_version(session, page_id)
                if version is None:
                    raise PermanentProcessingError("Source text is unavailable")
                _, _, payload = await results._load(session, version.id, context.document_id)
                text, fragments, structure = extraction_input(
                    payload, pages[page_id], include_structure=True
                )
                texts[page_id] = (version.id, text, fragments, structure)
    if context.kind != "extraction" and image_pages:
        catalog = {}
        profile_name = remote_profile(settings.ocr_node_engine)
        comparison_engines = (
            settings.ocr_node_compare_engines
            if settings.ocr_node_compare_document_id == context.document_id
            else ()
        )
        if not settings.ocr_node_url:
            if (
                not settings.ocr_catalog_path
                or not settings.ocr_weights_root
                or not settings.ocr_profile
            ):
                raise PermanentProcessingError("OCR not configured")
            profile_name = settings.ocr_profile
            catalog = json.loads(settings.ocr_catalog_path.read_text(encoding="utf-8"))
            # Resolve executable before using an isolated cwd. Only trusted paths are used.
            for entry in catalog.values():
                profile = Profile.model_validate(entry)
                exe = profile.adapter.executable
                if "/" in exe or chr(92) in exe:
                    entry["adapter"]["executable"] = str(Path(exe).resolve())
            if profile_name not in catalog:
                raise PermanentProcessingError("Profile is absent")
        for page_id in image_pages:
            await context.report_stage("recognition")
            old = await results.published(context, page_id, "recognition")
            missing_comparisons = [
                engine
                for engine in comparison_engines
                if not await results.published(
                    context, page_id, "recognition", comparison_engine=engine
                )
            ]
            if old and not missing_comparisons:
                payload = old
            else:
                opened = await context.originals.open(context.document_id, page_id)
                try:
                    with TemporaryDirectory(prefix="genealogy-ocr-page-") as temp:
                        # Windows TEMP may use an 8.3 alias; storage requires a canonical root.
                        work = Path(temp).resolve()

                        # Only the temporary copy is accessible to the OCR adapter.
                        def prepare(work=work, opened=opened, page_id=page_id):
                            with (work / "image").open("xb") as dest:
                                while block := opened.stream.read(65536):
                                    dest.write(block)
                            with Image.open(work / "image") as image:
                                width, height = image.size
                            request = PageRequest(
                                processing_id=stable_id(context.attempt_id, page_id),
                                source_ids={
                                    "source_id": source_id,
                                    "document_id": context.document_id,
                                    "page_id": page_id,
                                },
                                image_id=stable_id("image", page_id),
                                image={
                                    "path": "image",
                                    "sha256": opened.metadata.sha256,
                                    "width": width,
                                    "height": height,
                                },
                                document_type=kind,
                                page_number=pages[page_id],
                                source={
                                    "description": title,
                                    "archive": json.dumps(archive_description, ensure_ascii=False),
                                },
                                language="ru",
                                script="unknown",
                                orthography="unknown",
                                model=profile_name,
                            )
                            if not settings.ocr_node_url:
                                store = LocalStorage(work)
                                store.write("request.json", request.model_dump(mode="json"))
                                store.write("catalog.json", catalog)
                            return request

                        page = await run_in_threadpool(prepare)
                        args = None
                        if not settings.ocr_node_url:
                            args = [
                                settings.ocr_python,
                                "-I",
                                "-m",
                                "genealogy_ocr",
                                "--request",
                                str(work / "request.json"),
                                "--catalog",
                                str(work / "catalog.json"),
                                "--image-root",
                                str(work),
                                "--weights-root",
                                str(settings.ocr_weights_root.resolve()),
                                "--output",
                                str(work / "out"),
                            ]
                        payload = old
                        if payload is None:
                            outcome = await recognize_page(args, work, settings, page, catalog)
                            payload = await results.publish(
                                context, page_id, "recognition", outcome.model_dump(mode="json")
                            )
                        for engine in missing_comparisons:
                            comparison = page.model_copy(
                                update={
                                    "processing_id": stable_id(context.attempt_id, page_id, engine),
                                    "model": remote_profile(engine),
                                }
                            )
                            outcome = await recognize_remote_page(
                                settings, comparison, work, engine=engine
                            )
                            await results.publish(
                                context,
                                page_id,
                                "recognition",
                                outcome.model_dump(mode="json"),
                                comparison_engine=engine,
                            )
                finally:
                    opened.stream.close()
            state = payload["data"]["status"]
            failed |= state == "failed"
            partial |= state == "partial"
            if state != "completed":
                ocr_errors.update(
                    error["code"] for error in payload["data"]["attempts"][-1]["result"]["errors"]
                )
            text, fragments, structure = extraction_input(
                payload, pages[page_id], include_structure=True
            )
            if text is not None:
                texts[page_id] = (payload["artifact_version_id"], text, fragments, structure)
    if image_pages and context.kind in {"integration", "recognition"}:
        async with results.database.transaction() as session:
            for page_id in context.page_ids:
                current = await current_text_version(session, page_id)
                if current is not None and current.artifact_kind == "correction":
                    _, _, payload = await results._load(session, current.id, context.document_id)
                    text, fragments, structure = extraction_input(
                        payload, pages[page_id], include_structure=True
                    )
                    texts[page_id] = (current.id, text, fragments, structure)
    # Preserve successful/partial page outputs and extract available text even if other pages fail.
    extraction_failed = None
    extraction_temporary = None
    extracted_ids = []
    if not ocr_only and settings.nlp_extraction_enabled:
        await context.report_stage("extraction")
        requests = [
            ExtractionRequest(
                document_id=context.document_id,
                page_id=page_id,
                source_id=source_id,
                input_version_id=version,
                text=text,
                fragments=fragments,
                structure=structure,
                document_type=kind,
                page_number=pages[page_id],
            )
            for page_id, (version, text, fragments, structure) in sorted(
                texts.items(), key=lambda item: pages[item[0]]
            )
        ]
        previous = None
        review_budget = ReviewBudget(settings.qwen.review_max_calls)
        from genealogy_api.reuse_session import DocumentReuse

        document_reuse = DocumentReuse(context, settings, requests)
        weights = review_weights(requests) if settings.qwen.staged_prose else [1] * len(requests)
        remaining_weight = sum(weights)
        try:
            for request, weight in zip(requests, weights, strict=True):
                allocation = (
                    page_budget(review_budget, weight, remaining_weight)
                    if settings.qwen.staged_prose
                    else review_budget
                )
                remaining_weight -= weight
                page_id = request.page_id
                version = request.input_version_id
                await context.report_stage("extraction")
                existing = await results.published(
                    context, page_id, "extraction", parent_id=version
                )
                resume_from = None
                # When an earlier page recovers, a continuation can acquire new evidence.
                if (
                    existing
                    and compatible_extraction(existing["data"], settings)
                    and compatible_continuation(existing["data"], previous)
                ):
                    saved = ExtractionResult.model_validate(existing["data"])
                    if saved.request != request:
                        raise IncompleteExtraction()
                    if (
                        settings.nlp_extraction_mode == "semantic"
                        and settings.qwen.semantic_pool
                        and existing["worker_attempt_id"] == context.attempt_id
                        and incomplete_extraction(saved)
                    ):
                        # A terminal partial page was already published by this attempt.
                        # Retrying another page cannot replace its immutable version.
                        extraction_failed = extraction_failed or IncompleteExtraction()
                        previous = saved
                        document_reuse.remember(saved)
                        if automatic_relationship_input(saved):
                            extracted_ids.append(page_id)
                        continue
                    if incomplete_extraction(saved):
                        resume_from = saved
                    else:
                        previous = saved
                        document_reuse.remember(previous)
                        if automatic_relationship_input(previous):
                            extracted_ids.append(page_id)
                        continue
                reuse_page = await document_reuse.page()
                try:
                    extra = {}
                    if settings.nlp_extraction_mode == "semantic" and settings.qwen.semantic_pool:
                        from genealogy_api.semantic_store import SemanticStore

                        end = min(
                            cycle_start + settings.processing_timeout_seconds * 0.93,
                            monotonic() + settings.nlp_page_timeout_seconds * 0.97,
                        )
                        extra["semantic_store"] = SemanticStore(
                            context, settings.qwen.semantic_pool, end
                        )
                        extra["semantic_store"].source_version = version
                    extracted = await bounded_extract_page(
                        request, previous, settings, allocation, reuse_page, resume_from, **extra
                    )
                except (ContinueSemantic, SemanticExhausted, LeaseLost):
                    raise
                except Exception as exc:
                    # Publication/DB/fencing errors remain outside this boundary. A failed
                    # NLP page cannot erase or prevent other immutable page results.
                    logger.warning("Extraction failed page=%s (%s)", page_id, type(exc).__name__)
                    if isinstance(exc, TimeoutError):
                        # Do not start further page threads after a page deadline expires.
                        extraction_temporary = TemporaryExtraction()
                        break
                    elif isinstance(exc, QwenUnavailable):
                        extraction_temporary = QwenExtractionUnavailable()
                        break  # A server outage affects the remaining records too.
                    elif isinstance(exc, (TransientProcessingError, TimeoutError, ConnectionError)):
                        extraction_temporary = extraction_temporary or TemporaryExtraction()
                    elif isinstance(exc, QwenContextExceeded):
                        extraction_failed = extraction_failed or QwenRecordTooLarge()
                    elif isinstance(exc, QwenGenerationLimit):
                        extraction_failed = extraction_failed or QwenGenerationExceeded()
                    elif isinstance(exc, QwenInvalidOutput):
                        extraction_failed = extraction_failed or InvalidQwenExtraction()
                    else:
                        extraction_failed = extraction_failed or IncompleteExtraction()
                    previous = None
                    continue
                await document_reuse.commit(reuse_page)
                data = extracted.model_dump(mode="json")
                if not existing or data != existing["data"]:
                    await results.publish(context, page_id, "extraction", data, parent_id=version)
                if automatic_relationship_input(extracted):
                    extracted_ids.append(page_id)
                if settings.nlp_extraction_mode == "semantic":
                    semantic_reasons = {
                        review.termination_reason
                        for review in extracted.reviews
                        if "semantic_window_v1" in review.reasons
                    }
                    if (
                        semantic_reasons & {"review_cancelled", "grounding_cancelled"}
                        or "Semantic page checkpoint: timeout" in extracted.limitations
                    ):
                        extraction_temporary = TemporaryExtraction()
                        break
                    if semantic_reasons & {"unavailable", "review_unavailable"}:
                        extraction_temporary = QwenExtractionUnavailable()
                        break
                if incomplete_extraction(extracted):
                    extraction_failed = extraction_failed or IncompleteExtraction()
                previous = extracted
                document_reuse.remember(extracted)
        finally:
            document_reuse.clear()
    relationship_result = None
    if settings.auto_relationship_inference and extracted_ids:
        from genealogy_api.relationship_pipeline import IncompleteRelationships
        from genealogy_api.relationship_pipeline import process as relationships

        incomplete = bool(extraction_failed or extraction_temporary) or (
            context.kind != "extraction" and (failed or partial)
        )
        try:
            relationship_result = await relationships(
                context, page_ids=extracted_ids if incomplete else None
            )
        except IncompleteRelationships:
            if not incomplete:
                raise
            # The relationship budget is recorded separately. An unfinished
            # extraction is still the prerequisite that must be retried first.
    if extraction_temporary:
        await context.report_stage("extraction")
        raise extraction_temporary
    if context.kind != "extraction" and (
        "timeout" in ocr_errors or "OCR_NODE_UNAVAILABLE" in ocr_errors
    ):
        await context.report_stage("recognition")
        if "timeout" in ocr_errors:
            raise OCRTimeout()
        raise OCRNodeUnavailable()
    if extraction_failed:
        await context.report_stage("extraction")
        raise extraction_failed
    if context.kind != "extraction" and (failed or partial):
        # Safe codes are mapped by Worker; outputs remain readable, full stage is failed for review.
        await context.report_stage("recognition")
        raise IncompleteOCR("OCR_PARTIAL" if partial or texts else "OCR_FAILED")
    if ocr_only:
        return HandlerResult(completed=True, stage="recognition")
    if not settings.nlp_extraction_enabled:
        await context.report_stage("extraction")
        raise ExtractionDisabled()
    return relationship_result or HandlerResult(
        completed=True, stage="extraction", allow_relationship_followup=False
    )


class IncompleteOCR(PermanentProcessingError):
    def __init__(self, code):
        self.code = code


class IncompleteExtraction(PermanentProcessingError):
    code = "EXTRACTION_PARTIAL"


class TemporaryExtraction(TransientProcessingError):
    code = "EXTRACTION_TEMPORARY"


class ExtractionDisabled(PermanentProcessingError):
    code = "NLP_EXTRACTION_DISABLED"


class QwenRecordTooLarge(PermanentProcessingError):
    code = "QWEN_CONTEXT_EXCEEDED"


class QwenGenerationExceeded(PermanentProcessingError):
    code = "QWEN_GENERATION_LIMIT"


class InvalidQwenExtraction(PermanentProcessingError):
    code = "QWEN_INVALID_OUTPUT"


class QwenExtractionUnavailable(TransientProcessingError):
    code = "QWEN_UNAVAILABLE"


class OCRTimeout(TransientProcessingError):
    code = "OCR_TIMEOUT"


class OCRNodeUnavailable(TransientProcessingError):
    code = "OCR_NODE_UNAVAILABLE"


def check_configuration(settings):
    """Worker startup gate, no inference, downloads or implicit profile choice."""
    import shutil
    from importlib.util import find_spec

    from genealogy_ocr.adapters import weight_inventory

    if settings.ocr_node_url:
        node_token(settings)
        return
    if not settings.ocr_catalog_path or not settings.ocr_weights_root or not settings.ocr_profile:
        raise ValueError("OCR configuration is incomplete")
    catalog = json.loads(settings.ocr_catalog_path.read_text(encoding="utf-8"))
    profile = Profile.model_validate(catalog[settings.ocr_profile])
    engine = profile.adapter.engine
    modules = {
        "rapidocr": ("rapidocr", "onnxruntime"),
        "paddleocr": ("paddleocr", "paddle"),
        "easyocr": ("easyocr",),
        "metric-htr": ("rapidocr", "onnxruntime", "torch", "torchvision"),
        "trocr-ru": ("torch", "transformers"),
        "qwen3-vl-2b": ("torch", "transformers"),
    }
    if engine.startswith("gpu-node-"):
        raise ValueError("A GPU Gateway profile requires OCR_NODE_URL")
    if any(find_spec(module) is None for module in modules.get(engine, ())):
        raise ValueError(f"Configured OCR engine {engine} is missing from this runtime")
    weight_inventory(profile.adapter, settings.ocr_weights_root)
    if engine == "tesseract" and shutil.which(profile.adapter.executable) is None:
        raise ValueError("Configured Tesseract executable is unavailable")


async def process_extraction(context):
    """Existing frozen-text NLP pipeline without an OCR provider startup requirement."""
    if context.kind != "extraction":
        raise PermanentProcessingError("Extraction-only handler requires an extraction job")
    return await process(context)
