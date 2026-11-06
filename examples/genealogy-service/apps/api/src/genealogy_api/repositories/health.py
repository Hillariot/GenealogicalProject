import psycopg
from redis.asyncio import Redis

from genealogy_api.config import Settings


class HealthRepository:
    """Only infrastructure probes; no domain tables or migrations yet."""

    def __init__(self, settings: Settings, redis: Redis):
        self.settings = settings
        self.redis = redis

    async def postgres(self) -> None:
        async with await psycopg.AsyncConnection.connect(
            host=self.settings.postgres_host,
            port=self.settings.postgres_port,
            dbname=self.settings.postgres_db,
            user=self.settings.postgres_user,
            password=self.settings.postgres_password.get_secret_value(),
            connect_timeout=3,
            options="-c statement_timeout=3000",
        ) as connection:
            async with connection.cursor() as cursor:
                await cursor.execute("SELECT 1")
                if await cursor.fetchone() != (1,):
                    raise RuntimeError("Unexpected database probe result")

    async def cache(self) -> None:
        if not await self.redis.ping():
            raise RuntimeError("Redis probe failed")
