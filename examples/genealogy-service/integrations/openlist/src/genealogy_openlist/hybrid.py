"""Local candidate retrieval with explicit, bounded live record reads."""

from .contracts import OpenListAdapterError
from .models import OpenListRecordRequest

OUTAGES = {"forbidden", "rate_limited", "maxlag", "timeout", "unavailable"}


class HybridOpenListAdapter:
    def __init__(self, local, remote):
        self.local = local
        self.remote = remote
        self.capabilities = local.capabilities

    async def search(self, request):
        # Candidate search and pinned candidate reads never call the upstream.
        return await self.local.search(request)

    async def get_record(self, request):
        request = OpenListRecordRequest.model_validate(request.model_dump())
        if request.snapshot_id is not None:
            return await self.local.get_record(request)
        try:
            return await self.remote.get_record(request)
        except OpenListAdapterError as error:
            if error.error.code not in OUTAGES:
                raise
            try:
                record = await self.local.get_record(request)
            except OpenListAdapterError:
                raise error from None
            return record.model_copy(
                update={
                    "limitations": (
                        *record.limitations,
                        f"Live revision could not be verified ({error.error.code}); archived data may be outdated",
                    )
                }
            )
