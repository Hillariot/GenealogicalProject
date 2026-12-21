"""Opt-in MediaWiki reads; runtime paraminfo gates all retrieval modules."""

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
from html.parser import HTMLParser

from genealogy_search.contracts import SearchCapabilities
from pydantic import ValidationError

from ._http import ReadTransport, failure, invalid
from .config import MediaWikiAPIMetadata, OpenListClientConfig
from .contracts import OpenListAdapterError
from .models import (
    OpenListHit,
    OpenListRecord,
    OpenListRecordRequest,
    OpenListReference,
    OpenListSearchRequest,
    OpenListSearchResult,
    site_provenance,
)

MODULES = ("main", "query", "query+search", "query+info", "query+revisions", "query+siteinfo")
TEXT_SEARCH = SearchCapabilities(modes=("normal",), fields=("text",))


def obj(value):
    if not isinstance(value, dict):
        raise invalid()
    return value


def sequence(value):
    if not isinstance(value, list):
        raise invalid()
    return value


def positive_id(value):
    if type(value) is not int or value <= 0:
        raise invalid("Expected a positive MediaWiki identifier")
    return value


class _Snippet(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


class MediaWikiClient:
    """One event loop/client, explicit lifecycle, serial operations and no import-time I/O."""

    def __init__(self, config: OpenListClientConfig, **transport_options):
        self.config = OpenListClientConfig.model_validate(config.model_dump())
        self._http = ReadTransport(self.config, **transport_options)
        self._lock = asyncio.Lock()
        self._metadata: MediaWikiAPIMetadata | None = None
        self._cursor_key = secrets.token_bytes(32)
        self._snippets = False
        self._revision_user = False

    @property
    def capabilities(self) -> SearchCapabilities:
        # Backend facade must be connected only after await inspect_api().
        return TEXT_SEARCH if self._metadata else SearchCapabilities(modes=(), fields=())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    async def aclose(self):
        await self._http.client.aclose()

    async def _run(self, work):
        try:
            async with asyncio.timeout(self.config.operation_timeout_seconds):
                async with self._lock:
                    if self._http.client.is_closed:
                        raise failure("unavailable", "MediaWiki client is closed")
                    return await work()
        except TimeoutError:
            raise failure("timeout", "MediaWiki operation timed out", retryable=True) from None
        except (ValidationError, KeyError, TypeError, ValueError, RecursionError):
            raise invalid() from None

    async def inspect_api(self) -> MediaWikiAPIMetadata:
        return await self._run(self._discover)

    async def _discover(self):
        if self._metadata is not None:
            return self._metadata
        data = await self._http.request(
            "paraminfo", {"action": "paraminfo", "modules": "|".join(MODULES)}
        )
        modules = sequence(obj(data.get("paraminfo")).get("modules"))
        by_path = {}
        for module in modules:
            module = obj(module)
            path = module.get("path")
            if not isinstance(path, str) or path in by_path:
                raise invalid()
            parameters = {}
            for param in sequence(module.get("parameters")):
                param = obj(param)
                name = param.get("name")
                if not isinstance(name, str) or name in parameters:
                    raise invalid()
                parameters[name] = param
            by_path[path] = parameters

        def parameter(path, name, values=()):
            param = by_path.get(path, {}).get(name)
            if param is None or (values and not set(values).issubset(sequence(param.get("type")))):
                raise failure(
                    "unsupported_query", "Required MediaWiki method or parameter is unavailable"
                )
            return param

        parameter("main", "action", ("query", "paraminfo"))
        parameter("main", "format", ("json",))
        if self.config.maxlag is not None:
            parameter("main", "maxlag")
            self._http.use_maxlag = True
        parameter("query", "prop", ("info", "revisions"))
        parameter("query", "list", ("search",))
        parameter("query", "meta", ("siteinfo",))
        for name in ("pageids", "titles", "revids"):
            parameter("query", name)
        parameter("query+siteinfo", "prop", ("general",))
        for name in ("search", "offset"):
            parameter("query+search", name)
        namespace = parameter("query+search", "namespace").get("type")
        # Observed MediaWiki 1.30 paraminfo uses a typed namespace selector,
        # not an enumeration. Namespace 0 is MediaWiki's main namespace.
        if namespace != "namespace" and not (
            isinstance(namespace, list)
            and any(type(value) is int and value == 0 for value in namespace)
        ):
            raise failure("unsupported_query", "Main-namespace search is unavailable")
        limit = parameter("query+search", "limit").get("max")
        positive_id(limit)
        self._snippets = "snippet" in sequence(parameter("query+search", "prop").get("type"))
        parameter("query+info", "prop", ("url",))
        revision_properties = parameter(
            "query+revisions", "prop", ("ids", "timestamp", "content", "contentmodel")
        )
        self._revision_user = "user" in sequence(revision_properties.get("type"))
        parameter("query+revisions", "limit")
        data = await self._http.request(
            "siteinfo", {"action": "query", "meta": "siteinfo", "siprop": "general"}
        )
        general = obj(obj(data.get("query")).get("general"))
        metadata = MediaWikiAPIMetadata(
            generator=general.get("generator"), modules=MODULES, max_search_limit=limit
        )
        self._metadata = metadata
        return metadata

    async def search(self, request: OpenListSearchRequest) -> OpenListSearchResult:
        request = OpenListSearchRequest.model_validate(request.model_dump())
        try:
            TEXT_SEARCH.require(request.criteria)
        except NotImplementedError:
            raise failure(
                "unsupported_query", "This client supports normal free-text search only"
            ) from None
        # Validate cursor before even discovery I/O.
        state = self._decode_cursor(request) if request.cursor else {"used": 0, "params": {}}
        return await self._run(lambda: self._search(request, state))

    def _fingerprint(self, request):
        content = json.dumps(
            {
                "query": request.criteria.model_dump(mode="json"),
                "endpoint": str(self.config.api_url),
                "max_results": self.config.max_results,
            },
            sort_keys=True,
            ensure_ascii=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(content.encode("ascii")).hexdigest()

    def _encode_cursor(self, request, params, used):
        body = json.dumps(
            {"v": 1, "query": self._fingerprint(request), "params": params, "used": used},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        payload = base64.urlsafe_b64encode(body).decode("ascii")
        return payload + "." + hmac.digest(self._cursor_key, body, "sha256").hex()

    def _decode_cursor(self, request):
        try:
            payload, signature = request.cursor.split(".")
            body = base64.b64decode(payload, altchars=b"-_", validate=True)
            if not hmac.compare_digest(
                hmac.digest(self._cursor_key, body, "sha256").hex(), signature
            ):
                raise ValueError
            state = obj(json.loads(body))
            if (
                set(state) != {"v", "query", "params", "used"}
                or state["v"] != 1
                or state["query"] != self._fingerprint(request)
                or type(state["used"]) is not int
                or not 0 <= state["used"] < self.config.max_results
            ):
                raise ValueError
            self._continuation_params(state["params"], previous=0)
            return state
        except (
            ValueError,
            KeyError,
            TypeError,
            RecursionError,
            ValidationError,
            OpenListAdapterError,
        ):
            raise failure(
                "unsupported_query", "Invalid, expired or mismatched search cursor"
            ) from None

    @staticmethod
    def _continuation_params(value, previous):
        value = obj(value)
        if not set(value).issubset({"sroffset", "continue"}) or "sroffset" not in value:
            raise invalid("Unsupported MediaWiki continuation")
        offset = value["sroffset"]
        if type(offset) is not int or not previous < offset <= 10000000:
            raise invalid("MediaWiki continuation did not advance")
        if "continue" in value and (
            not isinstance(value["continue"], str) or not 1 <= len(value["continue"]) <= 256
        ):
            raise invalid()
        return value

    async def _search(self, request, state):
        metadata = await self._discover()
        limit = min(
            request.criteria.limit,
            self.config.max_results - state["used"],
            metadata.max_search_limit,
        )
        params = {
            "action": "query",
            "list": "search",
            "srsearch": request.criteria.text,
            "srnamespace": 0,
            "srlimit": limit,
            "srprop": "snippet" if self._snippets else "",
            **state["params"],
        }
        data = await self._http.request("search", params)
        rows = sequence(obj(data.get("query")).get("search"))
        if len(rows) > limit:
            raise invalid("MediaWiki exceeded the requested search limit")
        if any(type(obj(row).get("ns")) is not int or row["ns"] != 0 for row in rows):
            raise invalid("MediaWiki search returned an unexpected namespace")
        ids = [positive_id(obj(row).get("pageid")) for row in rows]
        if len(ids) != len(set(ids)):
            raise invalid("MediaWiki returned duplicate search page IDs")
        references = {}
        if ids:
            info = await self._http.request(
                "search-info",
                {
                    "action": "query",
                    "prop": "info",
                    "inprop": "url",
                    "pageids": "|".join(map(str, ids)),
                },
            )
            for page in self._pages(info):
                if type(page.get("ns")) is not int or page["ns"] != 0:
                    raise invalid("Search page information has an unexpected namespace")
                ref = self._reference(page)
                if ref.page_id in references:
                    raise invalid()
                references[ref.page_id] = ref
            if set(references) != set(ids):
                raise invalid("Page information differs from search page IDs")
        items = []
        for row, page_id in zip(rows, ids, strict=True):
            if not isinstance(row.get("title"), str):
                raise invalid()
            snippet = row.get("snippet")
            if snippet is not None:
                if not isinstance(snippet, str) or len(snippet) > 10000:
                    raise invalid()
                parser = _Snippet()
                parser.feed(snippet)
                parser.close()
                snippet = "".join(parser.parts)
            items.append(OpenListHit(source=references[page_id], snippet=snippet))
        used = state["used"] + len(items)
        continuation = None
        if "continue" in data:
            continuation = obj(data["continue"])
        if "query-continue" in data:
            legacy = obj(data["query-continue"])
            if continuation is not None or set(legacy) != {"search"}:
                raise invalid("Conflicting or unsupported MediaWiki continuation")
            continuation = obj(legacy["search"])
        if continuation is not None:
            continuation = self._continuation_params(
                continuation, previous=state["params"].get("sroffset", 0)
            )
            if used >= self.config.max_results:
                return OpenListSearchResult(
                    items=tuple(items),
                    truncated=True,
                    limitations=("Configured maximum number of results reached",),
                )
            cursor = self._encode_cursor(request, continuation, used)
            return OpenListSearchResult(items=tuple(items), next_cursor=cursor, truncated=True)
        return OpenListSearchResult(items=tuple(items))

    @staticmethod
    def _pages(data):
        pages = obj(obj(data.get("query")).get("pages"))
        if not pages:
            raise failure("not_found", "No MediaWiki page was returned")
        return [obj(page) for page in pages.values()]

    @staticmethod
    def _reference(page):
        if "missing" in page or "invalid" in page:
            raise failure("not_found", "MediaWiki page does not exist or has an invalid title")
        return OpenListReference(
            page_id=positive_id(page.get("pageid")),
            title=page.get("title"),
            url=page.get("fullurl"),
        )

    @staticmethod
    def _check_title(query, requested, actual):
        for normalization in sequence(query.get("normalized", [])):
            normalization = obj(normalization)
            if normalization.get("from") == requested:
                requested = normalization.get("to")
        if requested != actual:
            raise invalid("MediaWiki returned an unrelated page title")

    async def get_record(self, request: OpenListRecordRequest) -> OpenListRecord:
        request = OpenListRecordRequest.model_validate(request.model_dump())
        if request.snapshot_id is not None:
            raise failure("unsupported_query", "An archive snapshot cannot be read from MediaWiki")
        return await self._run(lambda: self._get_record(request))

    async def get_page(self, *, page_id=None, title=None, revision_id=None) -> OpenListRecord:
        return await self.get_record(
            OpenListRecordRequest(page_id=page_id, title=title, revision_id=revision_id)
        )

    async def _get_record(self, request):
        await self._discover()
        expected_id = request.page_id
        if request.title is not None and request.revision_id is not None:
            info = await self._http.request(
                "title-info",
                {"action": "query", "prop": "info", "inprop": "url", "titles": request.title},
            )
            pages = self._pages(info)
            if len(pages) != 1:
                raise invalid()
            ref = self._reference(pages[0])
            self._check_title(info["query"], request.title, ref.title)
            expected_id = ref.page_id
        params = {
            "action": "query",
            "prop": "info|revisions",
            "inprop": "url",
            "rvprop": "ids|timestamp|content|contentmodel"
            + ("|user" if self._revision_user else ""),
        }
        if request.revision_id is not None:
            params["revids"] = request.revision_id
        else:
            params["rvlimit"] = 1
            params["pageids" if expected_id is not None else "titles"] = (
                expected_id or request.title
            )
        data = await self._http.request("record", params)
        if obj(data.get("query")).get("badrevids"):
            raise failure("revision_unavailable", "Requested MediaWiki revision is unavailable")
        pages = self._pages(data)
        if len(pages) != 1:
            raise invalid()
        page = pages[0]
        reference = self._reference(page)
        if expected_id is not None and reference.page_id != expected_id:
            raise invalid("Requested revision belongs to another page")
        if request.title is not None and expected_id is None:
            self._check_title(data["query"], request.title, reference.title)
        revisions = sequence(page.get("revisions", []))
        if not revisions or "texthidden" in revisions[0]:
            raise failure("revision_unavailable", "MediaWiki revision content is unavailable")
        if len(revisions) != 1:
            raise invalid()
        revision = obj(revisions[0])
        revision_id = positive_id(revision.get("revid"))
        if request.revision_id is not None and revision_id != request.revision_id:
            raise invalid("MediaWiki substituted a different revision")
        if (
            revision.get("contentmodel") != "wikitext"
            or revision.get("contentformat") != "text/x-wiki"
        ):
            raise invalid("Only explicit wikitext revision content is supported")
        content = revision.get("*")
        if not isinstance(content, str):
            raise invalid("Expected legacy MediaWiki revision text without slots")
        return OpenListRecord(
            source=reference,
            revision_id=revision_id,
            retrieved_at=self._http.utcnow(),
            revision_timestamp=revision.get("timestamp"),
            namespace=page.get("ns"),
            content=content,
            content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            provenance_details=site_provenance(
                reference.page_id,
                revision_id,
                revision_editor=revision.get("user") if "userhidden" not in revision else None,
            ),
        )
