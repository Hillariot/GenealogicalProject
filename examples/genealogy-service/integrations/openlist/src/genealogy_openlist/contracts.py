"""Read-only backend boundary; importing this module performs no external I/O."""

from typing import Protocol

from genealogy_search.contracts import SearchCapabilities

from .models import (
    OpenListError,
    OpenListRecord,
    OpenListRecordRequest,
    OpenListSearchRequest,
    OpenListSearchResult,
)


class OpenListAdapterError(Exception):
    def __init__(self, error: OpenListError):
        self.error = error
        super().__init__(error.message)


class OpenListAdapter(Protocol):
    """Capabilities must describe verified retrieval AND filtering behavior.

    Unsupported criteria/modes raise OpenListAdapterError(unsupported_query)
    before I/O; no criterion may be silently dropped. An empty result is a
    successful search, never a replacement for an upstream failure.
    """

    @property
    def capabilities(self) -> SearchCapabilities: ...

    async def search(self, request: OpenListSearchRequest) -> OpenListSearchResult:
        """Honor limit and cursor; return candidates with no identity confidence."""
        ...

    async def get_record(self, request: OpenListRecordRequest) -> OpenListRecord:
        """Verify page/revision ownership; never substitute an unavailable revision."""
        ...
