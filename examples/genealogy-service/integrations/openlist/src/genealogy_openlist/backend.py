"""Optional projection onto A's existing provider; no FastAPI dependency in the core."""

from __future__ import annotations

from typing import TYPE_CHECKING

from genealogy_search.models import SearchQuery

from .contracts import OpenListAdapter, OpenListAdapterError
from .models import OpenListSearchRequest, OpenListSearchResult

if TYPE_CHECKING:
    from genealogy_api.services.openlist import OpenListQuery, OpenListSource


class BackendOpenListProvider:
    """Explicitly injected facade, structurally compatible with OpenListProvider.

    A's endpoint remains a name-only source lookup. Rich queries and record
    details need a separately agreed backend integration in a later stage.
    """

    def __init__(self, adapter: OpenListAdapter):
        self.adapter = adapter

    async def search(self, query: OpenListQuery) -> list[OpenListSource]:
        # Reuse backend DTOs only when this optional integration is actually called.
        from genealogy_api.services.openlist import (
            OpenListQuery,
            OpenListSource,
            OpenListUnavailable,
        )

        query = OpenListQuery.model_validate(query.model_dump())
        request = OpenListSearchRequest(criteria=SearchQuery(text=query.name, limit=query.limit))
        try:
            self.adapter.capabilities.require(request.criteria)
            result = OpenListSearchResult.model_validate(
                (await self.adapter.search(request)).model_dump()
            )
        except (OpenListAdapterError, NotImplementedError) as exc:
            raise OpenListUnavailable("Open List provider could not complete the query") from exc
        if result.truncated and not result.items:
            raise OpenListUnavailable("Open List lookup did not finish")
        return [
            OpenListSource(
                id=hit.source.source_id,
                title=hit.source.title,
                url=hit.source.url,
            )
            for hit in result.items[: query.limit]
        ]
