"""Durable outbox publisher + expired lease recovery, independently supervised."""

import argparse
import asyncio
import logging
import signal
import sys

from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.queue_transport import RQTransport
from genealogy_api.services.queue import JobQueueService
from genealogy_api.worker import local_storage

logger = logging.getLogger(__name__)


async def run(settings, *, once=False):
    database = Database.from_settings(settings)
    transport = RQTransport(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except NotImplementedError:
            signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))
    service = JobQueueService(database, local_storage(settings), settings)
    try:
        while not stop.is_set():

            async def dispatch_and_clean():
                from genealogy_api.services.document_deletion import DocumentDeletionService

                await DocumentDeletionService(database, service.storage, settings).cleanup()
                from genealogy_api.services.nlp_cache import ManagedNLPCache
                from genealogy_api.services.results import ResultService

                await ManagedNLPCache(ResultService(database, settings, service)).cleanup()
                return await service.dispatch_once(transport)

            iteration = asyncio.create_task(dispatch_and_clean())
            stopping = asyncio.create_task(stop.wait())
            try:
                done, _ = await asyncio.wait(
                    [iteration, stopping], return_when=asyncio.FIRST_COMPLETED
                )
                if stopping in done:
                    iteration.cancel()
                    await asyncio.gather(iteration, return_exceptions=True)
                    break
                await iteration
            except Exception as exc:
                logger.error("Dispatcher iteration deferred (%s)", type(exc).__name__)
            finally:
                stopping.cancel()
                await asyncio.gather(stopping, return_exceptions=True)
            if once:
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.outbox_poll_seconds)
            except TimeoutError:
                pass
    finally:
        transport.close()
        await database.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    logging.basicConfig(level=settings.log_level)
    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        runner.run(run(settings, once=args.once))


if __name__ == "__main__":
    main()
