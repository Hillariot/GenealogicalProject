"""Test-only spawn target. No network except an explicitly guarded loopback test PostgreSQL."""

import asyncio

from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.schemas.relationships import InferRequest, RelationDecisionRequest
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.auth import Principal
from genealogy_api.services.relationships import RelationshipService
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool


def race(operation, url, connect_args, roots, body, start, output):
    async def execute():
        database = Database(
            create_async_engine(
                url, connect_args=connect_args, poolclass=NullPool, hide_parameters=True
            )
        )
        settings = Settings(
            _env_file=None,
            postgres_password="test-only",
            file_storage_root=roots[0],
            result_storage_root=roots[1],
        )
        try:
            service = RelationshipService(database, settings)
            principal = Principal("api-researcher", "api-researcher", "researcher", "test-only")
            if operation == "infer":
                return await service.infer(InferRequest.model_validate(body), principal)
            return await service.decide(
                body["id"],
                RelationDecisionRequest.model_validate(
                    {k: v for k, v in body.items() if k != "id"}
                ),
                principal,
            )
        finally:
            await database.close()

    if not start.wait(20):
        output.put(("error", "start timeout"))
        return
    try:
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            output.put((200, runner.run(execute())))
    except ServiceError as e:
        output.put((e.status_code, e.message))
    except Exception as e:
        output.put(("error", type(e).__name__))
