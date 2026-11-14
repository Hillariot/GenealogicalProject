from functools import cached_property

import psycopg
from alembic.config import Config
from alembic.script import ScriptDirectory
from redis.asyncio import Redis

from genealogy_api.config import Settings


class HealthRepository:
    """Connectivity and exact deployed Alembic heads; never applies migrations."""

    def __init__(self, settings: Settings, redis: Redis):
        self.settings = settings
        self.redis = redis

    @cached_property
    def migration_heads(self) -> frozenset[str]:
        # Read the deployed revision graph, without executing env.py or opening a DB.
        scripts = ScriptDirectory.from_config(Config(str(self.settings.alembic_config_path)))
        heads = frozenset(scripts.get_heads())
        if not heads:
            raise RuntimeError("Deployed migration graph has no heads")
        return heads

    async def postgres(self) -> None:
        expected_heads = self.migration_heads
        async with await psycopg.AsyncConnection.connect(
            host=self.settings.postgres_host,
            port=self.settings.postgres_port,
            dbname=self.settings.postgres_db,
            user=self.settings.postgres_user,
            password=self.settings.postgres_password.get_secret_value(),
            connect_timeout=3,
            options="-c statement_timeout=3000 "
            + self.settings.database_url.query.get("options", ""),
        ) as connection:
            async with connection.cursor() as cursor:
                await cursor.execute("SELECT version_num FROM alembic_version")
                applied_heads = frozenset(row[0] for row in await cursor.fetchall())
                if applied_heads != expected_heads:
                    raise RuntimeError("Database migration revision is not ready")

    async def cache(self) -> None:
        if not await self.redis.ping():
            raise RuntimeError("Redis probe failed")
