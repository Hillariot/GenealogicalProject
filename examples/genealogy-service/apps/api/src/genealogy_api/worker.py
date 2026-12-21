"""Standalone RQ worker. PostgreSQL is authoritative, RQ delivery is at-least-once."""

import argparse
import asyncio
import logging
import sys

from genealogy_extraction.semantic_resume import ContinueSemantic, SemanticExhausted
from rq import Worker
from rq.serializers import JSONSerializer
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.file_storage import LocalFileStorage
from genealogy_api.processing import (
    HandlerResult,
    LeaseLost,
    PermanentProcessingError,
    ProcessingContext,
    TransientProcessingError,
    load_handler,
)
from genealogy_api.queue_transport import RQTransport, redis_connection
from genealogy_api.service_errors import (
    ResultIntegrityError,
    ResultStorageUnavailable,
    ServiceError,
)
from genealogy_api.services.documents import OriginalImageService
from genealogy_api.services.queue import JobQueueService

logger = logging.getLogger(__name__)


def local_storage(settings):
    return LocalFileStorage(
        settings.file_storage_root,
        max_bytes=settings.max_upload_bytes,
        max_pixels=settings.max_image_pixels,
        max_dimension=settings.max_image_dimension,
    )


async def run_delivery(delivery_id, service, handler=None):
    claimed = await service.claim(delivery_id)
    if claimed is None:
        return False
    job_id, attempt_id, document_id, kind, pages, token = claimed
    try:
        handler = (
            handler
            if handler is not None
            else load_handler(
                "genealogy_api.relationship_pipeline:process"
                if kind == "genealogy"
                else service.settings.processing_handler
            )
        )
    except Exception:
        await service.finish(job_id, token, failure_code="HANDLER_CONFIGURATION")
        return False

    async def report_stage(stage):
        await service.heartbeat(job_id, token, stage)

    from genealogy_api.services.results import ResultService

    context = ProcessingContext(
        job_id,
        attempt_id,
        document_id,
        kind,
        pages,
        token,
        OriginalImageService(service.database, service.storage),
        report_stage,
        ResultService(service.database, service.settings, service),
        reuse_user_id=await service.reuse_principal(job_id, token),
    )

    heartbeat_stop = asyncio.Event()

    async def pulse():
        while not heartbeat_stop.is_set():
            try:
                await asyncio.wait_for(
                    heartbeat_stop.wait(), timeout=service.settings.job_heartbeat_seconds
                )
            except TimeoutError:
                await service.heartbeat(job_id, token)

    async def execute():
        result = await handler(context)
        if (
            isinstance(result, HandlerResult)
            and result.stage == "extraction"
            and result.allow_relationship_followup
            and service.settings.auto_relationship_inference
        ):
            from genealogy_api.relationship_pipeline import process

            result = await process(context)
        return result

    work = asyncio.create_task(
        asyncio.wait_for(execute(), timeout=service.settings.processing_timeout_seconds)
    )
    heartbeat = asyncio.create_task(pulse())
    try:
        done, _ = await asyncio.wait([work, heartbeat], return_when=asyncio.FIRST_COMPLETED)
        if heartbeat in done:
            try:
                heartbeat.result()
            except Exception as exc:
                logger.warning("Heartbeat unavailable job=%s (%s)", job_id, type(exc).__name__)
            raise LeaseLost()
        result = work.result()
        if not isinstance(result, HandlerResult):
            raise PermanentProcessingError()
        return await service.finish(job_id, token, result=result)
    except ContinueSemantic:
        return await service.continue_semantic(job_id, token)
    except SemanticExhausted as exc:
        await service.finish(
            job_id, token, failure_code="SEMANTIC_EXHAUSTED", exhausted_reason=exc.reason
        )
    except LeaseLost:
        logger.warning("Processing lease lost job=%s", job_id)
        return False
    except PermanentProcessingError as exc:
        code = getattr(exc, "code", "HANDLER_PERMANENT")
        logger.warning(
            "Processing permanent failure job=%s code=%s type=%s", job_id, code, type(exc).__name__
        )
        if code not in {
            "OCR_PARTIAL",
            "OCR_FAILED",
            "EXTRACTION_PARTIAL",
            "RELATIONSHIPS_PARTIAL",
            "NLP_EXTRACTION_DISABLED",
            "QWEN_CONTEXT_EXCEEDED",
            "QWEN_GENERATION_LIMIT",
            "QWEN_INVALID_OUTPUT",
        }:
            code = "HANDLER_PERMANENT"
        await service.finish(job_id, token, failure_code=code)
    except TimeoutError:
        await service.finish(job_id, token, failure_code="HANDLER_TIMEOUT", transient=True)
    except TransientProcessingError as exc:
        logger.warning(
            "Processing temporary failure job=%s code=%s type=%s",
            job_id,
            exc.code,
            type(exc).__name__,
        )
        code = (
            exc.code
            if exc.code
            in {"OCR_TIMEOUT", "OCR_NODE_UNAVAILABLE", "EXTRACTION_TEMPORARY", "QWEN_UNAVAILABLE"}
            else "HANDLER_TEMPORARY"
        )
        await service.finish(job_id, token, failure_code=code, transient=True)
    except ResultStorageUnavailable:
        await service.finish(
            job_id, token, failure_code="RESULT_STORAGE_UNAVAILABLE", transient=True
        )
    except ResultIntegrityError:
        await service.finish(job_id, token, failure_code="RESULT_INTEGRITY")
    except (OperationalError, InterfaceError, PoolTimeout):
        await service.finish(job_id, token, failure_code="DATABASE_UNAVAILABLE", transient=True)
    except ServiceError as exc:
        await service.finish(
            job_id,
            token,
            failure_code="SOURCE_NOT_FINALIZED" if exc.status_code == 503 else "HANDLER_PERMANENT",
            transient=exc.status_code == 503,
        )
    except Exception as exc:
        logger.warning("Processing failed job=%s (%s)", job_id, type(exc).__name__)
        await service.finish(job_id, token, failure_code="HANDLER_PERMANENT")
    finally:
        work.cancel()
        heartbeat_stop.set()
        # Let an in-flight database heartbeat close its transaction before the loop exits.
        await asyncio.gather(work, heartbeat, return_exceptions=True)
    return False


def execute_delivery(delivery_id: str):
    settings = Settings()
    if not settings.processing_enabled:
        return

    async def run():
        database = Database.from_settings(settings)
        try:
            await run_delivery(
                delivery_id, JobQueueService(database, local_storage(settings), settings)
            )
        except Exception as exc:
            # Leave queued intents / leased rows for durable redelivery or recovery.
            logger.error("Delivery deferred for recovery (%s)", type(exc).__name__)
        finally:
            await database.close()

    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        runner.run(run())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--burst", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    logging.basicConfig(level=settings.log_level)
    if not settings.processing_enabled:
        logger.warning("Processing disabled; configure PROCESSING_HANDLER before starting Worker")
    if (
        settings.processing_enabled
        and settings.processing_handler == "genealogy_api.pipeline:process"
    ):
        from genealogy_api.pipeline import check_configuration

        check_configuration(settings)
    transport = RQTransport(settings, redis_connection(settings, worker=True))
    try:
        # Native Windows has no os.wait4: use RQ SimpleWorker in its own process.
        # Linux containers retain RQ's normal fork isolation and hard job timeouts.
        if sys.platform == "win32":
            from rq import SimpleWorker

            worker_class = SimpleWorker
        else:
            worker_class = Worker
        worker_class(
            [transport.queue],
            connection=transport.connection,
            serializer=JSONSerializer,
            log_job_description=False,
            worker_ttl=settings.worker_job_timeout_seconds + 120,
        ).work(burst=args.burst, with_scheduler=False)
    finally:
        transport.close()


if __name__ == "__main__":
    main()
