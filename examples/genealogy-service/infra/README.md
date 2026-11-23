# Local backend infrastructure

See [API setup and configuration](../apps/api/README.md).

From this directory:

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose exec api alembic upgrade head
```

Compose starts API, PostgreSQL, Redis, Worker and dispatcher. Data is retained in named volumes.
Processing is disabled by default until a trusted real handler is configured.
This configuration is exclusively for local development; production infrastructure is unchanged.

Database models and migration policy: [A-01.2 database guide](../apps/api/docs/database.md).

Original image API, storage limits, pending-intent recovery and production restrictions: [A-01.3 uploads](../apps/api/docs/uploads.md).

Durable queue, status/retry API, handler interface, all processing settings and native process commands: [A-01.4 processing](../apps/api/docs/processing.md).

B-03/A-01.5: apply migration 0003_a015, prepare local infra/ocr resources, and configure the explicit handler before enabling processing. JSON artifacts use results_data, separate from originals: [pipeline guide](../apps/api/docs/results.md).

A-01.6 requires migration 0004_a016 and an operator-created account before using any document routes. [Authentication, full local verification and backup/restore](../apps/api/docs/auth-operations.md).


## FIX-01 cookie transport

The HTTPS ingress and frontend/API must share an origin. `AUTH_COOKIE_SECURE` is forwarded
from `infra/.env` to the backend, defaulting to true even when Nginx uses an HTTP upstream.
Only isolated loopback HTTP development may explicitly set `AUTH_COOKIE_SECURE=false`.
No production Nginx configuration is included here; verify Cookie/Set-Cookie, custom CSRF/login
headers, the /api prefix and private/no-store responses on the actual ingress before release.
Do not use a Secure=false override in production. See the API auth operations guide.
