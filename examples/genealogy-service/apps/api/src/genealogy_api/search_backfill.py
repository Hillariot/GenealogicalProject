"""Explicit bounded maintenance; never invoked by a GET request."""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict

from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.services.results import ResultService
from genealogy_api.services.search_index import SearchIndexService


def main():
    parser = argparse.ArgumentParser(
        description="Index one bounded batch; resume using the returned run_id"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run-id")
    mode.add_argument("--repair", action="store_true")
    parser.add_argument("--after-page-id", default="")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()
    if not 1 <= args.limit <= 100:
        parser.error("limit must be 1..100")

    async def run():
        settings = Settings()
        database = Database.from_settings(settings)
        try:
            service = SearchIndexService(database, ResultService(database, settings))
            if args.repair:
                result = await service.repair(limit=args.limit, after_page_id=args.after_page_id)
            else:
                result = asdict(await service.backfill(run_id=args.run_id, limit=args.limit))
            print(json.dumps(result))
            return int(result["failed"] > 0)
        finally:
            await database.close()

    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        raise SystemExit(runner.run(run()))


if __name__ == "__main__":
    main()
