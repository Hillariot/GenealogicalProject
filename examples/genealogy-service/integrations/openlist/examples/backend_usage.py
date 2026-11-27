"""Backend-side usage; importing this file performs no I/O or database writes."""

from genealogy_openlist.adapter import OpenListBackendAdapter
from genealogy_openlist.backend_models import BackendAdapterConfig, BackendSearchResult
from genealogy_openlist.client import MediaWikiClient
from genealogy_openlist.config import OpenListClientConfig
from genealogy_openlist.person_models import PersonSearchRequest


async def find_candidates(
    client_config: OpenListClientConfig, request: PersonSearchRequest
) -> BackendSearchResult:
    # In a server, keep one client/adapter in the application lifespan instead.
    # The caller supplies the identifying User-Agent, API URL and request policy.
    async with MediaWikiClient(client_config) as client:
        adapter = OpenListBackendAdapter(client, config=BackendAdapterConfig(max_record_calls=10))
        result = await adapter.search(request)
        # Pass the full envelope to the backend, including errors/pending/excluded.
        # items are external proposals; do not pass them to a person repository.
        return result
