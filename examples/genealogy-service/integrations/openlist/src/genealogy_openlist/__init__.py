"""Open List contracts; the optional MediaWiki client is imported explicitly."""

from .config import MediaWikiAPIMetadata, OpenListClientConfig
from .contracts import OpenListAdapter, OpenListAdapterError
from .models import (
    ExternalAssertion,
    OpenListError,
    OpenListHit,
    OpenListRecord,
    OpenListRecordRequest,
    OpenListReference,
    OpenListSearchRequest,
    OpenListSearchResult,
)

__all__ = [
    "ExternalAssertion",
    "MediaWikiAPIMetadata",
    "OpenListClientConfig",
    "OpenListAdapter",
    "OpenListAdapterError",
    "OpenListError",
    "OpenListHit",
    "OpenListRecord",
    "OpenListRecordRequest",
    "OpenListReference",
    "OpenListSearchRequest",
    "OpenListSearchResult",
]
