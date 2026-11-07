# Local backend infrastructure

See [API setup and configuration](../apps/api/README.md).

From this directory:

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose exec api alembic upgrade head
```

Compose starts the API, PostgreSQL and Redis. Data is retained in named volumes.
This configuration is exclusively for local development; production infrastructure is unchanged.

Database models and migration policy: [A-01.2 database guide](../apps/api/docs/database.md).

Original image API, storage limits, pending-intent recovery and production restrictions: [A-01.3 uploads](../apps/api/docs/uploads.md).
