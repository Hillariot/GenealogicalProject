import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping

from genealogy_api.schemas.health import Health

Probe = Callable[[], Awaitable[None]]
logger = logging.getLogger(__name__)


class HealthService:
    def __init__(self, probes: Mapping[str, Probe], timeout: float):
        self.probes = probes
        self.timeout = timeout

    async def ready(self) -> Health:
        async def check(name: str, probe: Probe):
            try:
                await asyncio.wait_for(probe(), timeout=self.timeout)
                return name, "ok"
            except Exception as exc:
                # Log only the type: connection errors may contain credentials.
                logger.warning("Dependency unavailable: %s (%s)", name, type(exc).__name__)
                return name, "unavailable"

        checks = dict(await asyncio.gather(*(check(n, p) for n, p in self.probes.items())))
        return Health(
            status="ok" if all(v == "ok" for v in checks.values()) else "degraded", checks=checks
        )
