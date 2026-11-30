# Infrastructure for «Истоки»

For the complete application, run `docker compose up --build` from the repository root. That local configuration includes the frontend and automatic Alembic migrations without a required `.env`.

The commands below describe the separate opt-in backend/production configurations in this directory.

See [API setup and configuration](../apps/api/README.md).
External llama.cpp/Qwen settings, independent NLP switches and saved-text processing:
[Qwen integration](../apps/api/docs/qwen-integration.md). Both base Compose configurations
forward the existing QWEN__* environment settings; no model server is added.
For a future central/edge deployment, use the [deployment runbook](deployment.md).
The [GPU OCR Worker guide](gpu-ocr.md) describes the remote option and rollout order.

For the local backend, copy `.env.example` to the ignored `.env` and set a disposable
`POSTGRES_PASSWORD` before running these commands from this directory:

```powershell
docker compose up --wait -d postgres redis
docker compose run --rm --no-deps api alembic upgrade head
docker compose up --build -d api dispatcher worker
```

Base Compose starts API, PostgreSQL, Redis, Worker and dispatcher. Data is retained in named volumes.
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
The deployment [edge template](nginx/edge.conf.example) and
[central web configuration](../apps/web/nginx.conf.template) need operator review before use.
Verify Cookie/Set-Cookie, custom CSRF/login headers, the /api prefix and private/no-store
responses on the actual ingress before release.
Do not use a Secure=false override in production. See the API auth operations guide.
