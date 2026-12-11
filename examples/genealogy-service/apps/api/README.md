# Genealogy API: A-01.1–A-01.6

The existing `apps/api` is the only backend. DevBridge itself remains a separate offline tool.
`stub.py` remains the contract-demo adapter; it is not used by the HTTP application.
A-01.2 adds SQLAlchemy models and Alembic migrations. See [database setup, schema and tests](docs/database.md).
A-01.3 adds original image uploads and document/page APIs: [storage and API guide](docs/uploads.md).
B-05.1 adds optional read-only external record search. See [OpenList setup and API](docs/openlist.md).
A-01.4 adds a durable RQ queue and job API: [processing, recovery and configuration](docs/processing.md).
A-01.5 integrates installed OCR/extraction with immutable results; A-01.6 adds Argon2id/Bearer authentication. Processing remains disabled until a trusted handler/profile is configured. C-01/C-02 supply mention matching, relationship evidence and researcher decisions; EXT-06 connects the built-in OCR pipeline to these stages automatically. Tree construction remains pending.
These routes are not ready for public production access.

EXT-06 details, partial-page recovery and independent control-report preparation:
[extraction pipeline](docs/extraction-pipeline.md). Actual checks and limitations:
[EXT-06 report](EXT-06-report.md). No extra service or frontend is required.

## Local Docker launch

From the repository root, run `docker compose up --build`. This starts the existing
React/Nginx frontend, FastAPI backend, PostgreSQL, Redis, worker and dispatcher.
A one-shot `migrate` service applies `alembic upgrade head` before backend processes start.
Named volumes retain database rows, originals and results between runs.

Frontend: http://localhost:3000. API: http://localhost:8000.
Swagger UI: http://localhost:8000/docs. OpenAPI: http://localhost:8000/openapi.json.
The root local Compose explicitly enables `DOCS_ENABLED=true`; `Settings` defaults to
false, so production and the existing infra configuration keep public documentation off.
Set `DOCS_ENABLED=false` in the root `.env` and recreate the API to disable both endpoints.
ReDoc and the unused OAuth redirect stay disabled in either mode.

No `.env`, GPU, model weights, external API or production secrets are required for the
root local configuration. Processing stays disabled and jobs report `awaiting_handler`.
Create test accounts with `docker compose exec api python -m genealogy_api.users create
--login viewer-test --role viewer` (and similarly for `researcher`). Passwords are prompted.
See the [root README](../../../../README.md) for complete instructions and REST examples.

`/health/live` checks the process; `/health/ready` verifies migration heads, PostgreSQL
and Redis. The latter returns 503 while dependencies are unavailable.
`docker compose down` preserves data; `docker compose down --volumes` deletes it.
Changing database credentials does not change the password in an existing database volume.

The separate `infra/compose*.yaml` files remain available for explicit OCR and release
configurations; their required credentials and manual migration procedures still apply.

## Qwen3-8B / llama.cpp

Existing EXT-09/EXT-10 client, extraction and matching are reused. Both Compose configurations
forward all nested Qwen settings; NLP stages remain independently opt-in. Frozen-text
extraction can run without an OCR gateway. See [configuration, REST, failures and retries](docs/qwen-integration.md).

## Configuration

Copy `infra/.env.example` to `infra/.env` for Compose. Do not commit `.env`.
Environment variables take precedence over `.env`. The sample password is for local development.

| Variable | Default / example | Meaning |
|---|---|---|
| API_PORT | 8000 | Host port (Compose only) |
| APP_NAME | Genealogy API | OpenAPI/service title |
| DOCS_ENABLED | false (true in root local Compose) | Serve `/docs` and `/openapi.json` |
| LOG_LEVEL | INFO | DEBUG, INFO, WARNING, ERROR, CRITICAL |
| CORS_ORIGINS | ["http://localhost:3000"] | JSON array of allowed web origins |
| POSTGRES_HOST | postgres in Compose; localhost directly | PostgreSQL hostname |
| POSTGRES_PORT | 5432 | PostgreSQL port |
| POSTGRES_DB | genealogy | Database |
| POSTGRES_USER | genealogy | Database user |
| POSTGRES_PASSWORD | required | Database password, hidden in settings repr |
| REDIS_URL | redis://redis:6379/0 in Compose | Redis URL; localhost directly |
| DEPENDENCY_TIMEOUT_SECONDS | 3 | Per-probe timeout, >0 and <=30 seconds |

CORS permits GET and POST for the configured origins, without credentials. Logging writes method, path, status and duration to stdout; query strings,
request bodies and connection strings are omitted. Errors use a JSON `error` field.

## Python launch and automated tests

From `apps/api`, Python 3.12+:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-test.lock
python -m pip install --no-deps --no-build-isolation ../../services/recognition ../../services/extraction ../../services/genealogy ../../services/search ../../integrations/openlist
python -m pip install --no-deps --no-build-isolation -e .
$env:POSTGRES_PASSWORD = "local-development-only"
$env:FILE_STORAGE_ROOT = "$PWD/.files"
# Direct launch: PostgreSQL and Redis must be reachable at localhost or configured hosts.
uvicorn genealogy_api.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
python -m pytest
```

A-01.1 tests use an in-process ASGI client and block network connections. They cover health outcomes,
timeouts, probe commands, docs/OpenAPI, environment parsing, CORS and safe error responses.
They do not prove that Docker images build or that real services interoperate.
A-01.2/A-01.3 add explicitly opt-in PostgreSQL and real filesystem cases; see docs/database.md and docs/uploads.md.
`requirements.lock` pins runtime and build dependencies; `requirements-test.lock` adds test tools.
Container tags are explicit; bit-identical image reproducibility would also require registry digests.

## Scope

Local infrastructure, platform persistence, original image ingestion and durable background jobs. No production deployment, DNS/TLS changes, OCR, person analysis,
relationships, fake processing results or later A-01 functionality beyond queue infrastructure. The domain name from the
specification is not configured. Shared DevBridge config/contracts are unchanged.

Implementation follows FastAPI lifespan resource management and Docker Compose health dependencies:
- https://fastapi.tiangolo.com/advanced/events/
- https://docs.docker.com/compose/how-tos/startup-order/

B-03/A-01.5 adds the optional real OCR/extraction handler, append-only result storage and correction/reprocessing APIs: [results and pipeline](docs/results.md). C-01 matching is available: [matching API and replay](docs/matching.md). Kinship/tree stages remain absent.

A-01.6: [authentication, operator CLI, protected API and backup/restore](docs/auth-operations.md).

A-02.3: [structured evidence review and immutable manual corrections](docs/structured-review.md).

Health migration-head checks, optional RapidOCR Docker target, Central smoke checks and rollback: [operator guide](../../infra/health-rapidocr.md).

## Archive search

Researcher-only `POST /api/v1/archive-search` reuses C-03.1–C-03.5 in this application. See [request/response, authorization, pagination and C-01 review](docs/archive-search.md).


## Document privacy (A-05.2)

New documents accept multipart `visibility=shared|private`, defaulting to shared.
The server sets the owner from the current session. Private pages, originals,
results, jobs, search hits and derived evidence are isolated by the request database;
`viewer` remains read-only. Existing documents keep shared visibility.
See [ownership, migrations and API access](docs/document-access.md).

Hybrid NLP v3.2: [configuration, deployment and rollback](docs/hybrid-nlp.md).
