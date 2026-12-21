"""Streaming MediaWiki XML reader. The caller supplies an authorized file."""

from dataclasses import dataclass
from datetime import datetime
from xml.parsers import expat


@dataclass(frozen=True)
class XMLRevision:
    page_id: int
    title: str
    revision_id: int
    timestamp: datetime
    content: str | None
    editor: str | None


def revisions(stream, checksum):
    """Yield mainspace revisions and a boundary at the end of each page."""
    parser = expat.ParserCreate(namespace_separator="}")
    path = []
    page, revision, fragments, ready = {}, {}, [], []
    size = 0
    page_fields = {"title", "ns", "id"}
    revision_fields = {"id", "timestamp", "model", "format", "text"}

    def prohibited(*_args):
        raise ValueError("DTD and XML entity declarations are prohibited")

    parser.StartDoctypeDeclHandler = prohibited
    parser.EntityDeclHandler = prohibited
    parser.ExternalEntityRefHandler = prohibited

    def start(name, attrs):
        nonlocal size
        path.append(name.rsplit("}", 1)[-1])
        if len(path) > 32 or path[0] != "mediawiki":
            raise ValueError("Unsupported MediaWiki XML structure")
        if path == ["mediawiki", "page"]:
            page.clear()
        if path == ["mediawiki", "page", "revision"]:
            if not page_fields <= page.keys():
                raise ValueError("Missing MediaWiki page identity")
            revision.clear()
        if path[-1] in ("text", "username") and "deleted" in attrs:
            revision[f"{path[-1]}_hidden"] = True
        if path[-2:] == ["revision", "text"] or path[-1] in (
            "title",
            "ns",
            "id",
            "timestamp",
            "model",
            "format",
            "username",
        ):
            fragments.clear()
            size = 0
        if len(path) > 4 and path[3] == "text":
            raise ValueError("Revision text must be escaped XML character data")

    def characters(value):
        nonlocal size
        is_page = path[:-1] == ["mediawiki", "page"] and path[-1] in page_fields
        is_revision = (
            path[:-1] == ["mediawiki", "page", "revision"]
            and path[-1] in revision_fields
            and page.get("ns") == "0"
        )
        is_editor = path == ["mediawiki", "page", "revision", "contributor", "username"]
        if is_page or is_revision or is_editor and page.get("ns") == "0":
            size += len(value)
            maximum = 2_000_000 if path[-1] == "text" else 512
            if size > maximum:
                raise ValueError("MediaWiki XML field exceeds its size budget")
            fragments.append(value)

    def end(_name):
        if path[:-1] == ["mediawiki", "page"] and path[-1] in page_fields:
            if path[-1] in page:
                raise ValueError("Duplicate MediaWiki page field")
            page[path[-1]] = "".join(fragments)
        if path[:-1] == ["mediawiki", "page", "revision"] and path[-1] in revision_fields:
            if path[-1] in revision:
                raise ValueError("Duplicate MediaWiki revision field")
            revision[path[-1]] = "".join(fragments)
        if path == ["mediawiki", "page", "revision", "contributor", "username"]:
            revision["username"] = "".join(fragments)
        if path == ["mediawiki", "page", "revision"] and page.get("ns") == "0":
            timestamp = datetime.fromisoformat(revision["timestamp"].replace("Z", "+00:00"))
            page_id, revision_id = int(page["id"]), int(revision["id"])
            if min(page_id, revision_id) <= 0 or timestamp.tzinfo is None or not page["title"]:
                raise ValueError("Invalid MediaWiki revision identity")
            supported = (
                revision.get("model", "wikitext") == "wikitext"
                and revision.get("format", "text/x-wiki") == "text/x-wiki"
                and not revision.get("text_hidden")
            )
            ready.append(
                XMLRevision(
                    page_id,
                    page["title"],
                    revision_id,
                    timestamp,
                    revision.get("text") if supported else None,
                    None if revision.get("username_hidden") else revision.get("username") or None,
                )
            )
        if path == ["mediawiki", "page"] and page.get("ns") == "0":
            ready.append(None)
        path.pop()

    parser.StartElementHandler = start
    parser.CharacterDataHandler = characters
    parser.EndElementHandler = end
    while chunk := stream.read(65536):
        checksum.update(chunk)
        parser.Parse(chunk, False)
        yield from ready
        ready.clear()
    parser.Parse(b"", True)
    yield from ready
