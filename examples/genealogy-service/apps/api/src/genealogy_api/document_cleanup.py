"""Operator-invoked retry of already-authorized durable deletion intents only."""

import asyncio
import sys

from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.services.document_deletion import DocumentDeletionService
from genealogy_api.worker import local_storage


async def cleanup():
    settings = Settings()
    database = Database.from_settings(settings)
    try:
        await DocumentDeletionService(database, local_storage(settings), settings).cleanup()
    finally:
        await database.close()


if __name__ == "__main__":
    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        runner.run(cleanup())
