# A-01.2: PostgreSQL, sessions and migrations

A-01.2 extends the existing A-01.1 application. A-01.4 subsequently adds queue services and migration 0002_a014; see [processing](processing.md).
PostgreSQL is the runtime database. SQLite is used only for additional portable/offline tests.

## Current schema

The transactional core follows third normal form. Documents, pages, storage records,
users, sessions, job attempts and artifact versions each have their own keys and
references. Composite foreign keys keep page, job and version references within the
same document. The current Alembic chain ends at `0014_a052_job_page_integrity`.

Two parts intentionally duplicate data:

- `processing_jobs` holds the current attempt summary for scheduling and status
  queries. The queue service updates the summary and the attempt in one transaction
  under a row lock.
- `search_pages`, `search_text_chunks` and `search_mentions` project current versions
  with normalized text, name components and source metadata for search. They can be
  rebuilt from the stored artifacts and domain records. B-tree indexes support
  access and name filters, while GIN indexes support full-text search.

The repository root Compose runs `alembic upgrade head` in the `migrate` service
before the API and background processes start.

## Initial A-01.2 models

| Table | Purpose and relationships |
|---|---|
| documents | String ID, contract-compatible kind, title/description, external source_id, created_at/updated_at |
| document_pages | Document FK, unique (document_id, page_number), original file FK, archive_sheet and scan_number as original text |
| stored_files | Unique storage_key, MIME type, nonnegative size_bytes, lowercase 64-digit SHA-256, created_at |
| archive_references | Optional one-to-one document description; repository, fond, inventory, file, sheets, description |
| processing_jobs | Document FK, contract-compatible kind/status, stage, creation/start/end/error, current attempt summary |
| processing_job_attempts | Document/job composite FK, unique increasing attempt_number per job; independent status, times, stage, error |
| users | Unique login, viewer/researcher role, nullable password_hash, is_active, created_at; no authentication code |
| artifact_versions | Immutable references to result/correction files; document, optional page, processing attempt, parent version and author |

IDs default to `id_` plus UUID4 hex, and remain strings so existing contract IDs can be imported.
Types: newspaper, metric_book, revision_list, other. Job kinds: recognition, extraction, genealogy,
integration. States: queued, running, completed, failed, as in the existing contracts.
Dates are timezone-aware PostgreSQL timestamps; historical sheet/scan designations remain text.
Unknown archive fields can remain NULL. original_file_id is required for a persisted image page.
A single multipage source file may be referenced by several page records.

Foreign keys use RESTRICT to preserve sources and provenance. Composite foreign keys prevent
cross-document page, attempt and parent-version references. SHA-256 is not globally unique:
identical content can have distinct storage records. Storage keys are unique. This layer stores
metadata only and never reads, uploads or overwrites bytes at a storage key.

Artifact versions contain no OCR fields or genealogy payloads. An automatic artifact requires an
attempt; a researcher correction requires a parent version and user. Update/delete triggers make
these references append-only. Payloads remain separately stored files. This small platform ledger
preserves original automatic outputs without implementing B/C result schemas. Authentication,
author permissions, per-page/kind lineage validation and immutable object-storage writes must be
implemented by future authorized services; the user FK alone does not prove the author's identity.

## Sessions and transactions

Settings.database_url uses SQLAlchemy URL.create with the existing POSTGRES_* configuration;
passwords with @, colon or percent are not concatenated or written to alembic.ini.
The async SQLAlchemy engine uses psycopg, pool_pre_ping and hidden SQL parameter logging.
It is constructed during FastAPI lifespan, connects lazily and is disposed on shutdown.
Each Database.transaction() creates a separate AsyncSession, commits on success and rolls back
on exceptions or cancellation. Repositories/services flush as needed but never commit for callers.
Future routes should use Depends(get_session, scope="function") so commit errors reach the
existing JSON error handler before a response is sent. Do not share a session across async tasks.

ProcessingJobService serializes transitions using SELECT FOR UPDATE on the job.
A-01.4 queue operations also lock the document first and enforce one active job per document. It creates one
attempt with each initial/retry operation, preserves completed attempts and updates the current
job summary in the same transaction. Direct SQL must maintain this summary/attempt agreement;
CHECK constraints cannot enforce equality across rows. The low-level service itself does not dispatch work. Timestamps and
error/state consistency are checked in both job and attempt tables. Terminal job failures in
this initial state machine must have a started_at time; pre-start cancellation is not modeled.

`/health/live` checks the API process. `/health/ready` checks PostgreSQL and Redis
connectivity. Alembic revision is checked separately with `alembic current`.

## Migration commands

From `examples/genealogy-service/infra` after copying `.env.example` to `.env`:

```powershell
docker compose up --build -d
docker compose exec api alembic upgrade head
docker compose exec api alembic current
docker compose exec api alembic check
```

Alternatively, from apps/api with Python environment activated and POSTGRES_* pointing to the
intended local database:

```powershell
python -m pip install -r requirements-test.lock
python -m pip install --no-deps --no-build-isolation -e .
python -m alembic upgrade head
python -m alembic current
python -m alembic check
# Emit PostgreSQL SQL for review without connecting:
python -m alembic upgrade head --sql
```

`0001_a012` creates eight tables, foreign keys, indexes, CHECK/UNIQUE constraints and append-only
artifact triggers. The revision is frozen and does not import live ORM models. Repeating upgrade
head retains data and does no work once current. PostgreSQL DDL is transactional. Initial downgrade
is deliberately disabled because dropping the schema destroys original source/provenance data.
Do not use alembic stamp to bypass a partially prepared or unrelated database. Back up existing
local data before applying future migrations; resolve any pre-existing table-name collisions explicitly.

Alembic files are copied into the API Docker image. A-01.4 adds Worker/dispatcher services using
the same volumes and introduces 0002_a014 (outbox, leases and active-job uniqueness). Initial
0001_a012 is unchanged. Upgrade preserves legacy rows; duplicate active jobs require explicit
reconciliation. Queue downgrade is disabled to preserve history. See processing.md for details.
No credentials are stored in migration source or generated SQL.

## Tests

From apps/api:

```powershell
python -m pytest -q
```

This runs A-01.1 tests, SQLite constraints/transaction tests and offline PostgreSQL DDL generation.
Real PostgreSQL cases skip unless explicitly enabled:

```powershell
$env:GENEALOGY_TEST_POSTGRES_URL = "postgresql+psycopg://TEST_USER:TEST_PASSWORD@127.0.0.1:5432/genealogy_test"
python -m pytest -q
```

Supply a disposable local test database, never a production database. Test setup requires permission
to create/drop schemas. Tests only accept loopback hosts and a database name ending in `_test`.
Each test creates its own generated a012_test_* schema, applies Alembic there and drops only that
schema afterward. Never pass credentials through source files. The concurrency case runs only on
PostgreSQL; SQLite does not prove SELECT FOR UPDATE behavior. Windows async psycopg tests use a
Selector event loop. A-01.1 network prohibition remains in its existing tests.

## B/C integration boundaries

Shared contracts and other branches are unchanged. Document/DocumentPage/Source transport schemas
also require original_text, uncertain historical date values and source snapshots; these are NOT
implicitly serialized from ORM objects. Future module adapters must validate the complete contract
and explicitly map IDs, storage keys/image_reference and archival fields. This task does not invent
Source, Person, PersonMention, FactAssertion or Relationship database tables.

The experimental B interface in origin/devbridge/codex/recognition-decision additionally tracks
processing_id, attempt_id, result_sha256, correction author and based_on_result_sha256. Its filesystem
store is not a production SQL repository. Future agreed adapter work must map those IDs/digests
onto platform job attempts and file/version references, distinguish structured-result hashes from
stored byte hashes, and validate the domain schemas before recording artifacts.

Proposals for B/C ownership: versioned OCR/text payloads and source snapshots (B), person mentions,
facts and relationships with revision/dependency edges (C), and explicit Source transport mapping.
They should reference stable document/page IDs and artifact versions. No B/C algorithms or those
tables are implemented here. Uploads are implemented in A-01.3; A-01.4 adds infrastructure scheduling. Full B/C recalculation
semantics and authorization remain future work.

Reference APIs: https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html and
https://alembic.sqlalchemy.org/en/latest/cookbook.html#using-asyncio-with-alembic.

B-03/A-01.5 adds revision `0003_a015`: frozen extraction inputs and append-only structured JSON mirrors. See [result publication and recovery](results.md). Prior migrations remain frozen.

A-01.6 adds migration `0004_a016` for hashed session verifiers and login rate windows; users and immutable history remain unchanged. See [operations](auth-operations.md).

C-01 adds revision `0005_c015`: stable mention cards, per-page input selection, immutable matching records/keys, canonical proposals, revisions and authenticated decisions. Existing 0001–0004 data/migrations are unchanged. Run explicit projection backfill after upgrade; see [matching](matching.md).


## Unicode locale for the person catalogue

The catalogue applies PostgreSQL `lower` before filtering Russian text. Provision
its database with a Unicode-aware locale (for example ICU `ru-RU`); `C`/`POSIX`
locales do not fold Cyrillic names. UTF-8 encoding alone is insufficient. Check
`SELECT lower('ПЕТРОВ')` in the target database: the expected result is `петров`.
Integration verification uses a disposable ICU database and isolated schemas;
this does not change any existing database or imply historical identification.
