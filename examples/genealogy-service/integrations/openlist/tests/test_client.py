"""Synthetic legacy API examples based on docs, never presented as captured OpenList data."""

import asyncio
import copy
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from genealogy_openlist import OpenListAdapterError, OpenListSearchRequest
from genealogy_openlist.client import MediaWikiClient
from genealogy_openlist.config import OpenListClientConfig
from genealogy_search.models import SearchQuery
from pydantic import ValidationError

AGENT = "IstokiTests/0.1 (offline; contact@example.invalid)"


def paraminfo():
    # The prefix is separate from parameter names in MediaWiki paraminfo.
    definitions = {
        "main": {"action": ["query", "paraminfo"], "format": ["json"], "maxlag": "integer"},
        "query": {
            "prop": ["info", "revisions"],
            "list": ["search"],
            "meta": ["siteinfo"],
            "pageids": "integer",
            "titles": "string",
            "revids": "integer",
        },
        "query+search": {
            "search": "string",
            "namespace": [0, 1],
            "limit": "limit",
            "offset": "integer",
            "prop": ["snippet", "size"],
        },
        "query+info": {"prop": ["url"]},
        "query+revisions": {
            "prop": ["ids", "timestamp", "content", "contentmodel"],
            "limit": "limit",
        },
        "query+siteinfo": {"prop": ["general"]},
    }
    modules = []
    for path, params in definitions.items():
        parameters = [{"name": k, "type": v} for k, v in params.items()]
        for param in parameters:
            if param["type"] == "limit":
                param.update(min=1, max=500)
        modules.append({"path": path, "name": path.split("+")[-1], "parameters": parameters})
    return {"paraminfo": {"modules": modules}}


def page(page_id=42, title="Synthetic", **changes):
    return {
        "pageid": page_id,
        "ns": 0,
        "title": title,
        "fullurl": f"https://ru.openlist.wiki/Synthetic_{page_id}",
        **changes,
    }


def pages(*values):
    return {"query": {"pages": {str(p["pageid"]): p for p in values}}}


def revision(revid=7, content="Synthetic wikitext"):
    return {
        "revid": revid,
        "parentid": 6,
        "timestamp": "2026-11-01T12:00:00Z",
        "contentmodel": "wikitext",
        "contentformat": "text/x-wiki",
        "*": content,
    }


def search_response(*ids, continuation=None, legacy=False):
    result = {
        "query": {
            "search": [
                {
                    "pageid": p,
                    "ns": 0,
                    "title": "Synthetic",
                    "snippet": "A <span>name</span> &amp; date",
                }
                for p in ids
            ]
        }
    }
    if continuation is not None:
        if legacy:
            result["query-continue"] = {"search": {"sroffset": continuation}}
        else:
            result["continue"] = {"sroffset": continuation, "continue": "-||"}
    return result


class Harness:
    def __init__(self, replies=(), *, config=None, metadata=None, sleep=None):
        self.calls, self.waits, self.responses = [], [], []
        self.now = 0.0
        self.replies = list(replies)
        self.metadata = metadata or paraminfo()

        async def pause(delay):
            self.waits.append(delay)
            self.now += delay
            await asyncio.sleep(0)

        async def handle(request):
            self.calls.append(request)
            assert request.method == "GET"
            assert request.headers["User-Agent"] == AGENT
            assert "Authorization" not in request.headers
            params = request.url.params
            if params["action"] == "paraminfo":
                reply = copy.deepcopy(self.metadata)
            elif params.get("meta") == "siteinfo":
                reply = {"query": {"general": {"generator": "MediaWiki 1.30.0"}}}
            else:
                assert self.replies, f"Unexpected request: {params}"
                reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            if callable(reply):
                reply = await reply(request)
            if isinstance(reply, dict):
                reply = httpx.Response(200, json=reply)
            self.responses.append(reply)
            return reply

        self.client = MediaWikiClient(
            OpenListClientConfig(user_agent=AGENT, **(config or {})),
            transport=httpx.MockTransport(handle),
            sleep=sleep or pause,
            monotonic=lambda: self.now,
            utcnow=lambda: datetime(2026, 11, 27, tzinfo=UTC),
        )

    @property
    def queries(self):
        return [
            r
            for r in self.calls
            if r.url.params.get("meta") != "siteinfo" and r.url.params["action"] != "paraminfo"
        ]

    def run(self, offline, work):
        async def session():
            async with self.client:
                return await work()

        return offline.run_until_complete(session())


def query(text="Synthetic", cursor=None, limit=20):
    return OpenListSearchRequest(criteria=SearchQuery(text=text, limit=limit), cursor=cursor)


def test_discovery_is_lazy_and_gates_methods(offline):
    h = Harness()
    assert h.calls == [] and h.client.capabilities.fields == ()
    metadata = h.run(offline, h.client.inspect_api)
    assert metadata.generator == "MediaWiki 1.30.0"
    assert h.client.capabilities.fields == ("text",)
    assert len(h.calls) == 2
    assert h.calls[0].url.params["action"] == "paraminfo"
    assert "maxlag" not in h.calls[0].url.params
    assert h.calls[1].url.params["maxlag"] == "5"


def test_search_sends_unicode_and_gets_verified_source_urls(offline):
    h = Harness([search_response(42), pages(page())])
    result = h.run(offline, lambda: h.client.search(query("Иванов Иван")))
    assert result.items[0].source.source_id == "openlist:ru:42"
    assert result.items[0].snippet == "A name & date"
    assert result.items[0].review_required
    assert h.queries[0].url.params["srsearch"] == "Иванов Иван"
    assert h.queries[0].url.params["srnamespace"] == "0"
    assert h.queries[1].url.params["pageids"] == "42"
    assert all(r.is_closed for r in h.responses)


@pytest.mark.parametrize("legacy", [False, True])
def test_pagination_carries_upstream_continuation_and_stops_at_budget(offline, legacy):
    h = Harness(
        [
            search_response(42, continuation=1, legacy=legacy),
            pages(page()),
            search_response(43, continuation=2, legacy=legacy),
            pages(page(43)),
        ],
        config={"max_results": 2},
    )

    async def work():
        first = await h.client.search(query(limit=1))
        assert first.next_cursor and first.truncated
        second = await h.client.search(query(limit=1, cursor=first.next_cursor))
        assert second.items[0].source.page_id == 43
        assert second.truncated and second.next_cursor is None
        assert second.limitations
        assert h.queries[2].url.params["sroffset"] == "1"
        assert ("continue" in h.queries[2].url.params) is (not legacy)

    h.run(offline, work)


def test_cursor_is_bound_to_query_client_and_integrity_before_io(offline):
    h = Harness([search_response(42, continuation=1), pages(page())])

    async def work():
        first = await h.client.search(query(limit=1))
        cursor = first.next_cursor
        count = len(h.calls)
        for request in (query("Other", cursor, limit=1), query(cursor=cursor + "x", limit=1)):
            with pytest.raises(OpenListAdapterError) as error:
                await h.client.search(request)
            assert error.value.error.code == "unsupported_query"
        assert len(h.calls) == count

    h.run(offline, work)


def test_only_normal_text_search_is_supported_without_silent_filter_loss(offline):
    h = Harness()
    with pytest.raises(OpenListAdapterError) as error:
        h.run(
            offline,
            lambda: h.client.search(OpenListSearchRequest(criteria=SearchQuery(surname="Ivanov"))),
        )
    assert error.value.error.code == "unsupported_query"
    assert h.calls == []


def test_get_by_id_uses_legacy_content_and_explicit_revision(offline):
    h = Harness([pages(page(revisions=[revision(content="Точный текст")]))])
    record = h.run(offline, lambda: h.client.get_page(page_id=42))
    assert record.content == "Точный текст"
    assert record.revision_id == 7 and record.revision_timestamp.tzinfo is not None
    assert record.assertions == () and record.review_required
    params = h.queries[0].url.params
    assert params["pageids"] == "42" and params["rvlimit"] == "1"
    assert "rvslots" not in params and "formatversion" not in params
    assert record.provenance_details.source_license == "CC BY-SA 3.0"
    assert str(record.provenance_details.revision_url).endswith("curid=42&oldid=7")


@pytest.mark.parametrize("upstream_code", ["search-text-disabled", "search-title-disabled"])
def test_search_disabled_is_nonretryable_and_keeps_card_reads_available(offline, upstream_code):
    h = Harness([{"error": {"code": upstream_code}}, pages(page(revisions=[revision()]))])

    async def work():
        with pytest.raises(OpenListAdapterError) as error:
            await h.client.search(OpenListSearchRequest(criteria=SearchQuery(text="Synthetic")))
        assert error.value.error.code == "unsupported_query"
        assert error.value.error.upstream_code == upstream_code
        assert not error.value.error.retryable
        return await h.client.get_page(page_id=42)

    assert h.run(offline, work).revision_id == 7
    assert len(h.queries) == 2


def test_get_by_title_uses_server_normalization(offline):
    reply = pages(page(title="Synthetic record", revisions=[revision()]))
    reply["query"]["normalized"] = [{"from": "synthetic_record", "to": "Synthetic record"}]
    h = Harness([reply])
    result = h.run(offline, lambda: h.client.get_page(title="synthetic_record"))
    assert result.source.title == "Synthetic record"
    assert h.queries[0].url.params["titles"] == "synthetic_record"


def test_title_and_revision_are_resolved_and_page_ownership_checked(offline):
    h = Harness([pages(page()), pages(page(revisions=[revision()]))])
    record = h.run(offline, lambda: h.client.get_page(title="Synthetic", revision_id=7))
    assert record.revision_id == 7
    assert h.queries[0].url.params["titles"] == "Synthetic"
    assert h.queries[1].url.params["revids"] == "7"
    assert "rvlimit" not in h.queries[1].url.params


@pytest.mark.parametrize(
    "reply,code",
    [
        ({"query": {"pages": {"-1": {"title": "Absent", "missing": ""}}}}, "not_found"),
        ({"query": {"badrevids": {"7": {"revid": 7, "missing": ""}}}}, "revision_unavailable"),
        (pages(page(revisions=[{"revid": 7, "texthidden": ""}])), "revision_unavailable"),
        (pages(page(43, revisions=[revision()])), "invalid_response"),
        (pages(page(revisions=[revision(revid=8)])), "invalid_response"),
        (pages(page(revisions=[revision() | {"contentmodel": "json"}])), "invalid_response"),
        (pages(page(revisions=[revision() | {"*": None}])), "invalid_response"),
        (
            pages(page(fullurl="https://elsewhere.example/record", revisions=[revision()])),
            "invalid_response",
        ),
    ],
)
def test_bad_missing_or_substituted_revisions_do_not_become_records(offline, reply, code):
    h = Harness([reply])
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.get_page(page_id=42, revision_id=7))
    assert error.value.error.code == code
    assert len(h.queries) == 1


@pytest.mark.parametrize(
    "first",
    [
        httpx.ConnectError("DNS or connection failure"),
        httpx.ReadTimeout("Read timeout"),
        httpx.Response(503, headers={"Retry-After": "3"}),
        httpx.Response(429, headers={"Retry-After": "3"}),
        httpx.Response(200, json={"error": {"code": "maxlag", "info": "busy"}}),
        httpx.Response(200, json={"error": {"code": "ratelimited", "info": "busy"}}),
    ],
)
def test_transient_failures_retry_with_spacing_and_same_read(offline, first):
    h = Harness([first, search_response()])
    result = h.run(offline, lambda: h.client.search(query()))
    assert result.items == ()
    assert len(h.queries) == 2
    assert h.queries[0].url == h.queries[1].url
    assert h.waits and min(h.waits) >= 1
    if isinstance(first, httpx.Response) and first.status_code == 200:
        assert max(h.waits) >= (5 if first.json()["error"]["code"] == "maxlag" else 1)


def test_retry_exhaustion_is_bounded_and_keeps_cooldown(offline):
    h = Harness([httpx.Response(429, headers={"Retry-After": "7"}) for _ in range(3)])

    async def work():
        with pytest.raises(OpenListAdapterError) as error:
            await h.client.search(query())
        assert error.value.error.code == "rate_limited"
        assert error.value.error.retry_after_seconds == 7
        assert len(h.queries) == 3
        assert h.client._http.next_request_at >= h.now + 7

    h.run(offline, work)


def test_retry_after_http_date_and_large_delay_do_not_retry_early(offline):
    date = format_datetime(datetime(2026, 11, 27, tzinfo=UTC) + timedelta(seconds=90), usegmt=True)
    h = Harness([httpx.Response(503, headers={"Retry-After": date})])
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.retry_after_seconds == 90
    assert len(h.queries) == 1
    assert h.client._http.next_request_at >= h.now + 90


@pytest.mark.parametrize(
    "reply,code",
    [
        (httpx.Response(403, text="captcha"), "forbidden"),
        (httpx.Response(401), "forbidden"),
        (httpx.Response(302, headers={"Location": "https://other.example/"}), "forbidden"),
        (httpx.Response(404), "api_error"),
        (httpx.Response(200, text="<html>captcha</html>"), "invalid_response"),
        (
            httpx.Response(200, content=b"{broken", headers={"Content-Type": "application/json"}),
            "invalid_response",
        ),
        (httpx.Response(200, json=[]), "invalid_response"),
        ({"error": {"code": "search-text-disabled"}}, "unsupported_query"),
        ({"warnings": {"query": {"*": "ignored parameter"}}}, "unsupported_query"),
        ({"query": {"search": "invalid"}}, "invalid_response"),
    ],
)
def test_access_api_and_malformed_errors_never_become_empty_success_or_loop(offline, reply, code):
    h = Harness([reply])
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.code == code
    assert len(h.queries) == 1


def test_missing_capability_fails_before_search(offline):
    metadata = paraminfo()
    metadata["paraminfo"]["modules"] = [
        m for m in metadata["paraminfo"]["modules"] if m["path"] != "query+search"
    ]
    h = Harness(metadata=metadata)
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.code == "unsupported_query"
    assert h.queries == []


def test_server_limit_and_local_maximum_are_both_honored(offline):
    metadata = paraminfo()
    search = next(m for m in metadata["paraminfo"]["modules"] if m["path"] == "query+search")
    next(p for p in search["parameters"] if p["name"] == "limit")["max"] = 1
    h = Harness([search_response()], metadata=metadata, config={"max_results": 2})
    h.run(offline, lambda: h.client.search(query(limit=20)))
    assert h.queries[0].url.params["srlimit"] == "1"


def test_response_byte_budget_closes_stream_and_fails_without_retries(offline):
    h = Harness(
        [httpx.Response(200, content=b" " * 5000, headers={"Content-Type": "application/json"})],
        config={"max_response_bytes": 4000},
    )
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.code == "invalid_response"
    assert h.responses[-1].is_closed


def test_parallel_callers_are_serialized(offline):
    active = maximum = 0

    async def delayed(request):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        active -= 1
        return httpx.Response(200, json=search_response())

    h = Harness([delayed, delayed])

    async def work():
        return await asyncio.gather(h.client.search(query()), h.client.search(query()))

    h.run(offline, work)
    assert maximum == 1


def test_total_deadline_and_cancellation_release_client_lock(offline):
    async def slow(request):
        await asyncio.sleep(1)

    h = Harness([slow], config={"operation_timeout_seconds": 0.01})
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.code == "timeout"
    assert not h.client._lock.locked()


def test_external_cancellation_is_not_converted_or_retried(offline):
    started = asyncio.Event()

    async def slow(request):
        started.set()
        await asyncio.sleep(10)

    h = Harness([slow, search_response()])

    async def work():
        await h.client.inspect_api()
        task = asyncio.create_task(h.client.search(query()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not h.client._lock.locked()
        result = await h.client.search(query())
        assert result.items == ()
        assert len(h.queries) == 2

    h.run(offline, work)


def test_endpoint_timeout_and_user_agent_are_configured(offline):
    h = Harness(
        [search_response()],
        config={
            "api_url": "https://mirror.example/mw/api.php",
            "request_timeout_seconds": 2.5,
            "requests_per_second": 0.5,
        },
    )
    h.run(offline, lambda: h.client.search(query()))
    assert all(r.url.host == "mirror.example" for r in h.calls)
    assert h.queries[0].extensions["timeout"]["read"] == 2.5
    assert min(h.waits) >= 2


@pytest.mark.parametrize(
    "values",
    [
        {"user_agent": "Generic"},
        {"user_agent": "Product/1.0\r\nX: injected"},
        {"api_url": "http://ru.openlist.wiki/api.php"},
        {"api_url": "https://u:p@ru.openlist.wiki/api.php"},
        {"api_url": "https://ru.openlist.wiki/api.php?action=edit"},
        {"max_retries": -1},
        {"requests_per_second": 0},
        {"operation_timeout_seconds": float("inf")},
        {"max_results": True},
    ],
)
def test_invalid_configuration(values):
    with pytest.raises(ValidationError):
        OpenListClientConfig(**({"user_agent": AGENT} | values))


@pytest.mark.parametrize(
    "bad",
    [
        {"continue": {"sroffset": 0, "continue": "-||"}},
        {"continue": {"sroffset": 1, "action": "edit"}},
        {"continue": None},
        {"query-continue": {"other": {"offset": 1}}},
    ],
)
def test_invalid_continuation_is_not_a_false_complete_page(offline, bad):
    h = Harness([search_response() | bad])
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.code == "invalid_response"


def test_server_cooldown_is_honored_by_next_call_even_when_retry_was_declined(offline):
    h = Harness(
        [httpx.Response(429, headers={"Retry-After": "7"}), search_response()],
        config={"max_retry_delay_seconds": 2},
    )

    async def work():
        with pytest.raises(OpenListAdapterError):
            await h.client.search(query())
        failed_at = h.now
        await h.client.search(query())
        assert h.now - failed_at >= 7
        assert len(h.queries) == 2

    h.run(offline, work)


def test_zero_retries_and_empty_search_are_distinct(offline):
    h = Harness([httpx.ConnectError("offline")], config={"max_retries": 0})
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.retryable
    assert len(h.queries) == 1


def test_fetch_requires_one_selector_before_io(offline):
    h = Harness()
    with pytest.raises(ValidationError):
        h.run(offline, lambda: h.client.get_page(page_id=42, title="Other"))
    assert h.calls == []


def test_invalid_compressed_content_is_a_typed_nonretryable_failure(offline):
    class BrokenEncodedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"not-gzip-data"

    response = httpx.Response(
        200,
        stream=BrokenEncodedStream(),
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    h = Harness([response])
    with pytest.raises(OpenListAdapterError) as error:
        h.run(offline, lambda: h.client.search(query()))
    assert error.value.error.code == "invalid_response"
    assert len(h.queries) == 1
    assert response.is_closed


def test_discovery_accepts_observed_namespace_parameter_type(offline):
    """Real OpenList paraminfo uses type=namespace, not an enum of namespace IDs."""
    import json
    from pathlib import Path

    fixture = json.loads(
        (Path(__file__).parent / "fixtures/observed-paraminfo-subset.json").read_text(
            encoding="utf-8"
        )
    )
    h = Harness(metadata={"paraminfo": {"modules": fixture["modules"]}})
    metadata = h.run(offline, h.client.inspect_api)
    assert metadata.max_search_limit == 500
    assert h.client.capabilities.fields == ("text",)


@pytest.mark.parametrize("namespace_type", ["string", "integer", [1, 2], None])
def test_discovery_rejects_namespace_metadata_without_main_namespace(offline, namespace_type):
    metadata = paraminfo()
    module = next(m for m in metadata["paraminfo"]["modules"] if m["path"] == "query+search")
    next(p for p in module["parameters"] if p["name"] == "namespace")["type"] = namespace_type
    h = Harness(metadata=metadata)
    with pytest.raises(OpenListAdapterError):
        h.run(offline, h.client.inspect_api)
    assert len(h.calls) == 1
