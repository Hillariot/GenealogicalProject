"""Explicit offline snapshot maintenance: python -m genealogy_openlist.local_cli."""

import argparse
import json
import os
from pathlib import Path

from .local_index import LocalIndex
from .models import OpenListSnapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("initialize")
    ingest = commands.add_parser("ingest")
    ingest.add_argument("xml", type=Path)
    ingest.add_argument("--snapshot-id", required=True)
    ingest.add_argument("--captured-at", required=True)
    ingest.add_argument("--sha256", required=True, help="SHA-256 of the supplied decompressed XML")
    ingest.add_argument("--archive-url")
    ingest.add_argument("--declared-license")
    ingest.add_argument("--declared-license-url")
    activate = commands.add_parser("activate")
    activate.add_argument("snapshot_id")
    args = parser.parse_args()
    dsn = os.getenv("OPENLIST_LOCAL_DSN")
    if not dsn:
        parser.error("OPENLIST_LOCAL_DSN must identify the dedicated PostgreSQL index")
    index = LocalIndex(dsn, os.getenv("OPENLIST_LOCAL_SCHEMA", "openlist_index"))
    if args.command == "initialize":
        index.initialize()
    elif args.command == "ingest":
        snapshot = OpenListSnapshot(
            snapshot_id=args.snapshot_id,
            captured_at=args.captured_at,
            archive_sha256=args.sha256,
            archive_url=args.archive_url,
            declared_license=args.declared_license,
            declared_license_url=args.declared_license_url,
        )
        with args.xml.open("rb") as stream:
            print(json.dumps(index.ingest(stream, snapshot), sort_keys=True))
    else:
        index.activate(args.snapshot_id)


if __name__ == "__main__":
    main()
