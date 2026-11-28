# A-01.4: durable processing jobs

PostgreSQL holds the job, attempt history and transactional outbox. RQ/Redis transports only
an opaque outbox ID using JSONSerializer and a fixed internal callable. The API never accepts
a Python callable, storage path or handler name from a request. One worker handles one delivery
at a time; use a single worker service initially. Modules B/C are optional future integrations.

## Start locally

From `examples/genealogy-service/infra`:

```powershell
Copy-Item .env.example .env
# Set a disposable POSTGRES_PASSWORD in .env before continuing.
docker compose up -d --wait postgres redis
docker compose run --rm --no-deps api alembic upgrade head
docker compose up --build -d api dispatcher worker
docker compose exec api alembic current
docker compose exec api alembic check
docker compose logs -f api dispatcher worker
```

Apply migrations before creating jobs or enabling processing. The initial configuration intentionally
has `PROCESSING_ENABLED=false`, `AUTO_PROCESS_UPLOADS=false` and no handler. Manual requests create
real persistent `queued` jobs with stage `awaiting_handler`; they do not run or complete. Existing
outbox intents are dispatched after the same trusted handler configuration is enabled on all three
services. A nonempty configured path is required when enabled; an unavailable/invalid async callable
fails an actual claimed attempt safely. No production handler is included. Tests-only handlers are
under `tests/` and are not copied to the runtime image.

For a future installed, trusted B/C adapter, set `PROCESSING_HANDLER=package.module:function`, set
`PROCESSING_ENABLED=true`, optionally `AUTO_PROCESS_UPLOADS=true`, and recreate API, dispatcher and
worker with the same configuration. Do not put arbitrary or user-supplied module paths here.

For a native Python deployment with the same POSTGRES_*, REDIS_URL, FILE_STORAGE_ROOT and processing
settings (dependencies installed as described in the API README), run these as separate processes:

```powershell
python -m genealogy_api.dispatcher
python -m genealogy_api.worker
# Diagnostics: publish/recover once, or drain the currently available RQ messages.
python -m genealogy_api.dispatcher --once
python -m genealogy_api.worker --burst
```

Linux uses the standard fork-based RQ Worker, including RQ hard timeouts. Native Windows uses an
RQ SimpleWorker in a separate process because RQ 2.12 SpawnWorker requires unavailable `os.wait4`.
Windows has no per-job child isolation; use the Linux Compose configuration for deployment. One
worker process runs one job at a time. RQ handles warm SIGTERM shutdown (finish current delivery);
Compose grants 330 seconds by default, longer than its 300-second hard job limit. Dispatcher stops
its in-flight async iteration and rolls back on SIGTERM. A publication may already have succeeded
before rollback; subsequent delivery is safe. Forced termination is handled by lease recovery.
Graceful Linux container shutdown has not been verified on this Windows host without Docker.

## API

Manual enqueue/retry require an existing finalized document; status/history reads do not read files. Reads require authenticated viewer/researcher, mutations require researcher. See [A-01.6 authentication](auth-operations.md); set $token from sign-in. Public deployment still requires the documented acceptance and TLS checks.

```powershell
# Replace with an actual ID returned by document upload.
$documentId = 'id_from_upload'
$job = Invoke-RestMethod -Headers @{Authorization="Bearer $token"} -Method Post -Uri "http://localhost:8000/api/v1/documents/$documentId/process" -ContentType 'application/json' -Body '{"kind":"recognition"}'
Invoke-RestMethod -Headers @{Authorization="Bearer $token"} "http://localhost:8000/api/v1/jobs/$($job.id)"
Invoke-RestMethod -Headers @{Authorization="Bearer $token"} "http://localhost:8000/api/v1/documents/$documentId/jobs"
# Only for a failed job below its attempt limit:
Invoke-RestMethod -Headers @{Authorization="Bearer $token"} -Method Post "http://localhost:8000/api/v1/jobs/$($job.id)/retry"
```

POST process returns 202, GET status/history returns 200, POST retry returns 202. The process body
is optional; default kind is recognition. Supported kinds match the unchanged contract: recognition,
extraction, genealogy, integration. Unknown IDs return 404. An active job for the document, unfinished
source, invalid retry state or exhausted attempt limit returns 409. Invalid input returns 422;
unhandled infrastructure failures return a sanitized 500 through the existing error handler. API error/stage values are allowlisted: handler
exception text, traces, filesystem paths and credentials are never returned. Status includes job
and document IDs, kind, stage, timestamps, error, processing_enabled, rerun_requested, dispatch_error,
attempt_count, max_attempts and the ordered attempts (including safe failure codes).
Document history returns at most the latest 100 jobs and includes the same delivery errors as
individual job status. The document page shows failed attempts and offers a researcher an immediate
retry of a failed job that still has attempts available.

## Delivery, ownership and recovery

1. Document + page metadata + job + attempt + outbox intent commit together when auto-upload is
   enabled. Storage publishes the unchanged original before commit, and clears its pending journal
   only after commit. Dispatcher and worker verify all source bytes and reject pending/staged keys.
   An uncertain storage/commit outcome remains blocked for the A-01.3 reconciliation procedure.
2. Manual create/retry locks the document row. A partial unique index prevents more than one queued
   or running job per document, across all kinds. Competing manual requests return 409.
3. Dispatcher publishes due intents and retries failures. It does not consume the intent on send:
   only a committed PostgreSQL worker claim does that. Lost Redis messages, ambiguous sends and
   duplicate dispatcher publication are recoverable by redelivery while the attempt stays queued.
4. Claim locks document, job, attempt and intent in a consistent order. It assigns a random execution
   token, database-clock lease and heartbeat; repeated delivery cannot start a running/finished attempt.
5. A trusted async handler receives stable document/page/job/attempt IDs, execution_token,
   OriginalImageService and an awaitable report_stage callback. Reads verify originals. Only a typed
   HandlerResult(completed=True, stage=...) acknowledges success. Returning None is a permanent error.
6. A transient exception or timeout records a failed attempt and creates a new queued attempt/outbox
   with bounded exponential backoff. Recognized transient failures include OCR and extraction
   timeouts, unavailable result storage and database operational errors. Invalid OCR output,
   permanent extraction errors and result integrity errors stay failed for review. Default total
   attempts: 3, including the initial attempt; manual retry cannot bypass this limit. After exhaustion
   an explicit new process request creates a new job with its own preserved history.
7. Dispatcher recovers expired managed leases as WORKER_INTERRUPTED, preserving the failed attempt
   and retrying below the limit. Old execution tokens cannot heartbeat or publish accepted outcomes.
   PostgreSQL failure leaves intent/lease for recovery; no fake completed state is recorded.

States remain `queued -> running -> completed|failed`, and `failed -> queued` creates a new attempt.
Automatic retries preserve the last phase on the failed attempt. The four ProcessingJob contract
states are unchanged. RQ transport completion is not the application outcome; read PostgreSQL via
GET status. Adding a page to a queued job can coalesce into that job. Adding one while running records
rerun_requested for a follow-up. A retry with frozen extraction inputs retains that follow-up so
that a correction made during processing is included in subsequent analysis.

Within the same job, a retry reuses completed OCR pages and committed extraction outputs for the
same text version. It revisits failed or partial OCR and recalculates a continuation when earlier
evidence becomes available. Previous results and their attempt IDs remain in the version history.
Database writes stay inside the publication transaction and require a valid lease at commit.
On PostgreSQL, heartbeat locks the job row without taking the document lock. Result publication
and relationship analysis take their document locks, read ownership before starting work and
lock the job only for the final lease check. This lets heartbeat renew the same attempt while
publication writes artifacts and prepares indexes. Claim, recovery and completion still lock
the document before the job.

Delivery is at least once, not exactly once. Fencing protects platform state transitions. Future
handlers must separately make artifact writes/external effects idempotent and enforce the execution
token at publication; the platform cannot undo an arbitrary external side effect. CPU-bound B/C work
must not block the asyncio heartbeat. No artifact version is overwritten or deleted by this layer.
The Worker mounts originals read-only. The dispatcher can write the original and result
volumes to complete durable file deletion intents.

## Settings added in A-01.4

All values below are included in infra/.env.example and passed to the three backend services.

| Variable | Default | Meaning |
|---|---|---|
| PROCESSING_ENABLED | false | Permit dispatch/claim using a configured real handler |
| AUTO_PROCESS_UPLOADS | false | Transactionally create/coalesce work on document/page upload |
| PROCESSING_HANDLER | empty | Trusted async module:function; required when enabled |
| PROCESSING_MAX_ATTEMPTS | 3 | Total attempts per new job, 1..10; snapshotted on creation |
| PROCESSING_TIMEOUT_SECONDS | 240 | Async handler deadline, seconds |
| WORKER_JOB_TIMEOUT_SECONDS | 300 | RQ hard job timeout; must exceed handler deadline |
| WORKER_STOP_GRACE_PERIOD | 330s | Compose grace; keep above hard timeout plus shutdown margin |
| JOB_LEASE_SECONDS | 60 | Database lease; at least three heartbeat intervals |
| JOB_HEARTBEAT_SECONDS | 10 | Renew the owned running attempt |
| RETRY_BASE_SECONDS | 5 | Exponential retry base; 0 useful for isolated tests |
| RETRY_MAX_SECONDS | 300 | Maximum retry delay |
| OUTBOX_POLL_SECONDS | 2 | Dispatcher polling interval |
| OUTBOX_REDELIVERY_SECONDS | 60 | Republish an intent until a committed worker claim |
| QUEUE_NAME | genealogy | Validated RQ queue name |
| QUEUE_MESSAGE_TTL_SECONDS | 120 | Expire stale queued RQ deliveries |
| QUEUE_SOCKET_TIMEOUT_SECONDS | 2 | Producer Redis socket/connect timeout; worker read timeout is longer |
| POSTGRES_SCHEMA | empty | Optional trusted lowercase PostgreSQL search_path namespace, maximum 63 chars |

Empty POSTGRES_SCHEMA retains the standard search_path. Create a nondefault schema administratively
before applying migrations; this setting does not create a schema. Existing database passwords,
Redis URL, original storage and upload limits retain their previous meaning. Redis connections use
no automatic command retries; durable application retry is driven by the PostgreSQL outbox.

## Migration and verification

0002_a014 adds lease/retry fields, safe attempt failure_code, the active-document unique index and
job_outbox. 0001_a012 remains frozen. Before any mutation, upgrade refuses legacy duplicate active
jobs for a document, preserving their data; reconcile explicitly while services are stopped.
Legacy jobs/history are retained, not automatically executed or backfilled into the queue. Legacy
active jobs without outbox require explicit administrative reconciliation before new work on that
document. Downgrade is disabled to avoid dropping retained queue/history. Back up local data first.

From apps/api with the test environment installed:

```powershell
python -m pytest -q
# Optional disposable local PostgreSQL, requires create/drop schema privileges:
$env:GENEALOGY_TEST_POSTGRES_URL = 'postgresql+psycopg://TEST_USER:TEST_PASSWORD@127.0.0.1:5432/genealogy_test'
# Optional dedicated real Redis DB15 on loopback; do not use a shared Redis instance:
$env:GENEALOGY_TEST_REDIS_URL = 'redis://127.0.0.1:6379/15'
python -m pytest -q
```

Ordinary queue tests use explicitly fake in-memory Redis and a real temporary filesystem, with
SQLite plus opt-in PostgreSQL cases. Actual separate worker/dispatcher processes require PostgreSQL
and a TCP broker. Without real Redis, GENEALOGY_TEST_REDIS_EMULATOR=1 explicitly enables fakeredis's
TcpFakeServer for those process tests. That verifies Python process boundaries and actual PostgreSQL,
not Redis server behavior or Docker. No fake handler is used by the runtime application by default.
