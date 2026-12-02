"""Export a deterministic subset of the existing FastAPI OpenAPI without a server."""

import argparse
import json
import os
import tempfile
from pathlib import Path

from genealogy_api.config import Settings
from genealogy_api.main import create_app

WEB = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Fail if the checked-in export is stale"
    )
    args = parser.parse_args()
    schema = create_app(Settings(_env_file=None, postgres_password="unused-openapi-only")).openapi()
    schema["paths"] = {
        path: definition
        for path, definition in schema["paths"].items()
        if path.startswith(
            (
                "/api/v1/auth/",
                "/api/v1/archive-search",
                "/api/v1/documents",
                "/api/v1/jobs/",
                "/api/v1/relationships",
                "/api/v1/mentions",
                "/api/v1/matches",
                "/api/v1/openlist/search/advanced",
                "/api/v1/openlist/records",
                "/api/v1/openlist/decisions",
                "/api/v1/openlist/imports",
            )
        )
        and not path.endswith("/retry")
    }
    # Retain only components transitively referenced by this frontend's paths.
    references = set()

    def collect(value):
        if isinstance(value, dict):
            ref = value.get("$ref")
            if ref:
                references.add(ref.rsplit("/", 1)[-1])
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    collect(schema["paths"])
    components = schema["components"]["schemas"]
    while True:
        previous = set(references)
        for name in previous:
            collect(components[name])
        if references == previous:
            break
    schema["components"]["schemas"] = {name: components[name] for name in sorted(references)}
    destination = WEB / "src/api/openapi.json"
    content = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if destination.read_text(encoding="utf-8") != content:
            parser.exit(1, "Frontend OpenAPI is stale. Run scripts/export_openapi.py again.\n")
        return
    fd, temporary = tempfile.mkstemp(dir=destination.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
    os.replace(temporary, destination)
    print("Exported existing FastAPI contract:", len(schema["paths"]), "paths")


if __name__ == "__main__":
    main()
