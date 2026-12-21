from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Protocol

from genealogy_openlist.adapter import OpenListBackendAdapter
from genealogy_openlist.backend import BackendOpenListProvider
from genealogy_openlist.backend_models import BackendAdapterConfig
from genealogy_openlist.client import MediaWikiClient
from genealogy_openlist.config import OpenListClientConfig
from genealogy_openlist.contracts import OpenListAdapterError
from genealogy_openlist.extraction import OpenListRecordExtractor
from genealogy_openlist.hybrid import HybridOpenListAdapter
from genealogy_openlist.person_models import PersonSearchConfig
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from genealogy_api.config import Settings


class OpenListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=256)
    limit: int = Field(default=20, ge=1, le=50)


class OpenListSource(BaseModel):
    """An external source reference in the local API, independent of the upstream format."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)

    id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    title: str = Field(min_length=1, max_length=512)
    url: HttpUrl

    @field_validator("url")
    @classmethod
    def public_source_url(cls, url: HttpUrl) -> HttpUrl:
        if url.username is not None or url.password is not None:
            raise ValueError("Source URL must not contain credentials")
        return url


class OpenListResults(BaseModel):
    items: list[OpenListSource] = Field(max_length=50)


class OpenListProvider(Protocol):
    """A configured adapter translates validated external records to local sources."""

    async def search(self, query: OpenListQuery) -> Sequence[OpenListSource]: ...


class OpenListUnavailable(Exception):
    """A provider cannot currently return source references."""


class ManagedOpenListProvider(BackendOpenListProvider):
    def __init__(self, client: MediaWikiClient):
        super().__init__(client)
        self.client = client

    async def search(self, query: OpenListQuery) -> list[OpenListSource]:
        try:
            await self.client.inspect_api()
        except OpenListAdapterError as exc:
            raise OpenListUnavailable("Open List discovery is unavailable") from exc
        return await super().search(query)


@asynccontextmanager
async def configure_openlist(
    settings: Settings,
) -> AsyncIterator[tuple[BackendOpenListProvider, OpenListBackendAdapter] | None]:
    if not settings.openlist_enabled:
        yield None
        return

    timeout = settings.openlist_operation_timeout_seconds
    async with AsyncExitStack() as stack:
        mode = settings.openlist_source_mode
        if mode != "local":
            config = OpenListClientConfig(
                api_url=settings.openlist_api_url,
                user_agent=settings.openlist_user_agent,
                request_timeout_seconds=settings.openlist_request_timeout_seconds,
                operation_timeout_seconds=timeout,
                requests_per_second=settings.openlist_requests_per_second,
                max_retries=settings.openlist_max_retries,
            )
            remote = await stack.enter_async_context(MediaWikiClient(config))
        if mode == "remote":
            provider = remote
            legacy = ManagedOpenListProvider(remote)
        else:
            from genealogy_openlist.local_index import LocalIndex, LocalOpenListAdapter

            local = LocalOpenListAdapter(
                LocalIndex(
                    settings.openlist_local_dsn.get_secret_value(),
                    schema=settings.openlist_local_schema,
                    timeout_seconds=timeout,
                )
            )
            provider = local if mode == "local" else HybridOpenListAdapter(local, remote)
            legacy = BackendOpenListProvider(provider)
        adapter = OpenListBackendAdapter(
            provider,
            extractor=OpenListRecordExtractor(),
            config=BackendAdapterConfig(
                max_record_calls=settings.openlist_max_record_calls,
                operation_timeout_seconds=timeout,
            ),
            search_config=PersonSearchConfig(
                max_page_calls=settings.openlist_max_search_calls,
                operation_timeout_seconds=timeout,
            ),
        )
        yield legacy, adapter
