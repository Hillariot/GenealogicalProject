# A-01.6 — authentication and local operations

This is the shared historical-document catalog. All active authenticated viewers and researchers
can read it; there are no private per-owner documents or tenant ACLs. Do not store material that
requires per-document access isolation. Role checks do not prove that a historical person is deceased;
the researcher must apply the project's historical-data policy before upload/publication.

## Authentication decisions

Passwords use [argon2-cffi Argon2id](https://argon2-cffi.readthedocs.io/en/stable/api.html): 64 MiB,
3 iterations, parallelism 4, fresh random salt. New CLI passwords require 12..1024 characters;
login accepts existing credentials without normalization. Hashes can be upgraded after successful login.
Missing, disabled and invalid users receive the same 401. Null hashes from A-01.2 cannot sign in.
Only a locally trusted operator can create/modify accounts. There is no public registration or
network-facing administration API and no fixed/bootstrap password.

POST /api/v1/auth/login returns a fresh secrets.token_urlsafe(32) Bearer token (256 random bits).
Only its SHA-256 verifier and a password-hash digest are stored in PostgreSQL, never the token itself.
This follows the [OWASP session guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).
Opaque stateful tokens allow immediate logout/revocation without a JWT signing secret or Redis.
No signing/bootstrap secret is required; POSTGRES_PASSWORD stays in the existing environment/.env.
Protect the database credentials and local environment; do not put passwords/tokens in command argv,
URLs, logs or source control. Use TLS for every non-loopback deployment and a TLS reverse proxy
configured separately; production infrastructure has not been changed.

Non-browser clients may continue sending `Authorization: Bearer TOKEN`; query parameters and
X-Forwarded-For never authenticate. Browser login sends `X-Session-Mode: cookie` and receives
SessionRead (user, expires_at, csrf_token), without an access token in JSON. The same opaque
session token is placed in a host-only HttpOnly Secure SameSite=Lax `__Host-istoki_session`
cookie (Path=/, Max-Age=AUTH_SESSION_SECONDS plus absolute Expires). SHA-256 verifiers remain
in the existing AuthSession table. There is no new session store or schema migration.
On window focus or a rejected mutation, the frontend re-reads SessionRead to synchronize CSRF,
identity and the deadline after another tab changes the browser cookie. A late 401 from the previous
session cannot clear the newly restored session; an affected request can be retried explicitly.
Mutations are never replayed automatically.
GET /api/v1/auth/session authenticates that cookie and returns SessionRead to restore the
browser after a reload/reopen, including the original absolute deadline. No sliding renewal.
The frontend keeps only the CSRF value and display data in memory; no localStorage or
sessionStorage credentials. All browser calls, including original-image downloads, use
same-origin cookies. Bearer mode remains available for operator tools. GET /api/v1/auth/me returns id/login/role. POST /api/v1/auth/logout invalidates the
current token, 204. No refresh token; sign in again after expiry. Current role/is_active/hash are
checked on every request, so changes invalidate permissions immediately on the next request;
already authorized in-flight requests are not cancelled. Password reset/deactivation/CLI role change
revoke all that user's sessions. A changed hash also invalidates sessions if changed outside the CLI.

Cookie-authenticated mutations, including multipart uploads and logout, require X-CSRF-Token.
Its HMAC-SHA256 value is bound to the authenticated session verifier and checked in constant time
before endpoint execution/upload parsing. GET session restoration supplies it to the same-origin
client. It grants no authentication on its own. A value from another session cannot authorize a write.
Browser login requires the non-simple X-Session-Mode header; cross-site Fetch Metadata is rejected.
CORS deliberately allows neither credentials nor X-Session-Mode/X-CSRF-Token, so foreign origins
(including configured Bearer API origins) cannot read browser sessions or send credentialed writes.
The frontend and /api must share an origin. JSON login and SameSite=Lax add defense in depth.
Logout deletes the existing DB session and expires the cookie; replay of its token receives 401.
If logout fails in transit, the UI reports failure and allows retry rather than claiming revocation.
Expired/invalid/disabled/password-changed sessions remain rejected by the existing DB checks.
 Swagger UI, ReDoc and the HTTP OpenAPI schema are disabled; internal `app.openapi()` remains available for contract checks.

All API replies, including errors, carry private/no-store and nosniff. Application request logs
contain the matched route template, status and elapsed time, never headers/body/query or raw unknown
paths. SQL parameters are hidden; DB connection/operational errors return a generic 503; domain conflicts retain 409 and unexpected integrity failures remain generic 500. Disable raw-body/SQL/debug
logging in upstream servers too. Reverse-proxy/access logs must redact Authorization.

Login attempts share a PostgreSQL atomic per-direct-peer window, including rejected attempts.
Defaults: 20 requests / 300 seconds, 429 with Retry-After, 2 simultaneous 64 MiB password operations
per API process. Requests behind one reverse proxy share its bucket (forwarded IPs are untrusted);
deploy an additional edge rate policy if needed. This is not a distributed anti-bot service.

| Setting | Default | Range / meaning |
|---|---|---|
| AUTH_COOKIE_SECURE | true | Always Secure behind HTTPS/Nginx; false only for isolated loopback HTTP development/tests, using istoki_session_local instead |
| AUTH_SESSION_SECONDS | 3600 | Absolute lifetime, 60..86400 seconds, no sliding renewal |
| AUTH_LOGIN_MAX_REQUESTS | 20 | Per peer/window, 1..1000 |
| AUTH_LOGIN_WINDOW_SECONDS | 300 | 10..3600 seconds |
| MAX_CONCURRENT_PASSWORD_CHECKS | 2 | Per process, 1..8 |
| ENABLE_LOCAL_CORRECTIONS | false | Deprecated, ignored; cannot grant or deny authorization |

## Permission matrix and compatibility

| Route group | Anonymous | viewer | researcher |
|---|---|---|---|
| /health/live, /health/ready, /api/v1 | Public | Public | Public |
| /docs, /redoc, /openapi.json, /docs/oauth2-redirect | 404 | 404 | 404 |
| GET documents/pages/original image | 401 | Read | Read |
| GET results/version history/structured | 401 | Read | Read |
| GET jobs/status/document jobs | 401 | Read | Read |
| GET mentions, saved matches and relationships | 401 | Read | Read |
| POST `/api/v1/archive-search`, `/api/v1/matches/search` | 401 | Read-only search | Read-only search |
| POST document/page uploads | 401 | 403 | Create |
| DELETE document | 401 | 403 | Scoped deletion with CSRF for cookies |
| POST process/retry/reprocess | 401 | 403 | Execute configured stages |
| POST corrections | 401 | 403 | Append version as authenticated author |
| POST matching index, proposal refresh, match/relationship decisions, relationship inference and manual links | 401 | 403 | Write or run analysis |
| POST `/api/v1/openlist/search` | 401 | 403 | Query configured external provider |

Data routers authenticate before handling protected data. Missing, expired or invalid credentials
get 401 plus WWW-Authenticate: Bearer. Viewers get 403 on mutations. Cookie-authenticated POST
searches also use the existing CSRF check and return 403 if it fails. No static file
mounts or bearer-in-image-URL workaround exist; web clients fetch image bytes with session credentials.
There was no archive-metadata update route before this task; none was invented. Existing archive
metadata in uploads is researcher-only. Document deletion is researcher-only with cookie CSRF checks; see [FIX-02 deletion](document-deletion.md). No public registration/user-list API is added.

Read DTOs/shared Source/DocumentPage/PersonMention/FactAssertion contracts are unchanged.
All former anonymous data calls must now send a token (intentional security compatibility change).
Correction editor_id is optional/deprecated: omit it; if supplied and different from the authenticated
ID, 403. The service loads that authenticated active researcher again during publication. The old
ENABLE_LOCAL_CORRECTIONS gate is obsolete. Corrections stay separate immutable versions; base checksum
and parent page/document remain checked. Reprocess freezes exact text version IDs, stale and
depends_on_ids remain available to future C. No person merge/relationship/tree algorithm exists;
pipeline_status remains incomplete_module_c even when OCR/extraction jobs complete.

## FIX-01 deployment notes

No production change was applied. Deploy frontend and backend together. The public HTTPS site and
/api must remain on the same origin; leave AUTH_COOKIE_SECURE=true (default), including when
Nginx talks HTTP to Uvicorn. Secure does not depend on untrusted forwarded headers. The proxy must
pass Cookie, Set-Cookie and the X-Session-Mode/X-CSRF-Token headers, preserve the response no-store
policy and avoid logging credentials. Do not strip cookie attributes or add a Domain attribute.
No Nginx edit is necessary if this is already true; verify the effective configuration separately.
No database migration or production data cleanup is needed. Existing in-memory Bearer browser
sessions require one login after this frontend upgrade to obtain the cookie. Local HTTP development
must explicitly use AUTH_COOKIE_SECURE=false; this exception must not be used for production.
Compose forwards AUTH_COOKIE_SECURE from infra/.env (default true) to the shared backend environment;
the same setting can be passed directly to native Uvicorn. Vite development proxies /api on the
same origin. Its static preview alone is not a replacement for a reverse proxy serving /api.
The [deployment runbook](../../../infra/deployment.md) includes central and edge Nginx templates.
Review the effective HTTPS ingress separately before release.

Security rationale: [OWASP CSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).

## Local setup

From repository root in a Python 3.12 Backend venv:

```powershell
python -m pip install -r examples/genealogy-service/apps/api/requirements-test.lock
python -m pip install ./examples/genealogy-service/services/recognition ./examples/genealogy-service/services/extraction ./examples/genealogy-service/services/genealogy
python -m pip install --no-deps --no-build-isolation ./examples/genealogy-service/apps/api
```

For runtime-only installation use requirements.lock instead of requirements-test.lock. Configure
POSTGRES_HOST/PORT/DB/USER/PASSWORD, REDIS_URL, FILE_STORAGE_ROOT and separate RESULT_STORAGE_ROOT.
Existing source/result storage must remain stable across restarts. OCR settings and actual local
weights/profile are described in [results.md](results.md); no model is downloaded implicitly.
Start with processing disabled. Stop writers/Worker for the schema upgrade. From apps/api:

```powershell
alembic upgrade head
python -m genealogy_api.users create --login researcher --role researcher
python -m genealogy_api.users create --login reader --role viewer
uvicorn genealogy_api.main:create_app --factory --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop --no-access-log --no-proxy-headers
# Separate terminals, same settings, only after a real handler is configured:
python -m genealogy_api.dispatcher
python -m genealogy_api.worker
```

The native command explicitly selects SelectorEventLoop for Windows psycopg compatibility ([psycopg documentation](https://www.psycopg.org/psycopg3/docs/advanced/async.html)); Linux Compose keeps its compatible default.

The CLI prompts twice with getpass; choose your own secrets. Passwords have no command-line option.
Existing researchers can use set-password instead of creating a new ID. Other offline operator actions:
`set-role --login NAME --role viewer`, `disable`, `enable`, `set-password`, `revoke-sessions --login NAME`,
`revoke-all-sessions` (e.g. after restore), `prune-sessions` (expired tokens + rate windows).
There is no in-application admin role. The OS/database operator is trusted. Pruning rate windows
resets throttling, so perform it as controlled maintenance. CLI error output hides SQL/DSN/passwords.

Migration head is `0012_openlist_imports`, after `0011_openlist_reviews`, `0010_imp01_source_text`, `0009_fix02_deletion`, `0008_c032_search`, `0007_ocr03_page_scope`, `0006_c025_relationships` and `0005_c015`. The earlier chain 0001_a012 → 0002_a014 → 0003_a015 → 0004_a016 is unchanged. Apply the new migration with writers stopped before using document deletion; see [FIX-02 operations](document-deletion.md).
0004 adds session verifiers/rate windows; 0005 adds matching evidence/history without rewriting
users, documents, jobs or artifacts. See [matching API](matching.md). Matching-history downgrade is disabled.
Downgrade 0004 → 0003 removes only authentication state; it must never be used to run an older
unauthenticated API publicly. Earlier immutable result history downgrade remains forbidden.
Readiness checks required migration head and Redis; liveness does not require either. API never
silently applies migrations. Health replies expose availability only, not DB diagnostics.

## Isolated Docker acceptance (not yet verified on this host)

Run only on an isolated test machine. Do not reuse production .env, volumes, ports or database.
From infra, set a distinct COMPOSE_PROJECT_NAME or `-p` and unique API_PORT. Compose has no external
database/Redis host ports. Supply actual Linux Tesseract profile plus local Russian weights in
infra/ocr; the Windows Tesseract executable cannot run in this image. Do not download large weights
without approval. Example after creating your .env and trusted catalog:

```powershell
docker compose -p genealogy-a016-test up --build -d postgres redis
docker compose -p genealogy-a016-test run --rm api alembic upgrade head
docker compose -p genealogy-a016-test run --rm -it api python -m genealogy_api.users create --login researcher --role researcher
docker compose -p genealogy-a016-test up -d api dispatcher worker
docker compose -p genealogy-a016-test ps
```

Sign in through the existing Frontend or JSON login API, upload two real pages, poll returned /jobs/{id}, read
results and structured. Record document/page/source/job/attempt/version IDs, original and JSON SHA,
model/version/runtime. Before restart download originals/results with authenticated requests;
after `docker compose -p genealogy-a016-test restart` sign in if needed and compare exact bytes,
IDs/history/checksums. No full C success should appear.

A repeatable loopback-only HTTP verifier is included (stdlib only, prompts for the password,
never prints credentials, rejects redirects/proxies, sends real images, waits for real jobs):

```powershell
# From infra, after the above stack and account setup; choose actual historical JPEG/PNG paths.
python verify_backend.py --login researcher --image ABSOLUTE_PAGE_1 --image ABSOLUTE_PAGE_2 --output ../../../../.verification/a016-before.json
docker compose -p genealogy-a016-test restart
python verify_backend.py --login researcher --compare ../../../../.verification/a016-before.json --output ../../../../.verification/a016-after.json
```

Use any explicit output directory you own (the example path resolves to the repository’s ignored .verification directory). The second command sequence compares original bytes/hashes,
version IDs/hashes and structured counts, without rerunning OCR. It is a persistence smoke, not CER/WER
or fault-injection certification. The verifier itself performs no Docker mutation or model download.

In this disposable project only: stop worker while running OCR, verify lease recovery/new attempt,
restart dispatcher/worker, redeliver the same queue delivery and verify no duplicate automatic
attempt/page/kind versions; stop Redis temporarily and verify ready=503 plus durable queued outbox,
restart it and verify eventual progress. Test a deliberately damaged copy of a test original/blob
and restore the exact original bytes, expect safe integrity errors, never use a user's only copy.
Set a small OCR_PAGE_TIMEOUT_SECONDS and verify child processes disappear and no invalid publication
survives. Preserve logs without tokens and record each result; these instructions are not evidence
that Docker recovery/persistence passed here. `down -v` is deliberately absent.

Automated host regression with disposable loopback PostgreSQL database ending `_test` and a dedicated
real Redis instance/DB 15 (the queue tests require these safety constraints):

```powershell
$env:GENEALOGY_TEST_POSTGRES_URL='postgresql+psycopg://TEST_USER@127.0.0.1:TEST_PORT/GENEALOGY_test'
$env:GENEALOGY_TEST_REDIS_URL='redis://127.0.0.1:TEST_REDIS_PORT/15'
$env:GENEALOGY_TEST_REAL_OCR_ROOT='ABSOLUTE_PATH_TO_PREPARED_B02_TESSERACT_ROOT'
python -m pytest examples/genealogy-service/apps/api/tests -q
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
```

The legacy real Tesseract root test currently targets prepared native Windows artifacts. Linux Docker
OCR must be verified through the above authenticated HTTP sequence. Synthetic unit handlers, SQLite,
fakeredis TCP and real PostgreSQL/Redis/model inference must remain separately labelled.

## Backup, restore and orphan reconciliation

Use a coordinated offline snapshot: stop ingress/API, dispatcher and Worker; let bounded active work
finish or record recovery state. No API/Worker may write during copying. Keep PostgreSQL dump,
files_data and results_data from that same quiescent point, plus config/catalog/model digests and
schema version. Original pending/staging journals belong to the original volume and must be copied.
Preserve permissions; encrypt/access-restrict backups, which include user password hashes and source
materials. Never log or archive an unredacted .env with plaintext credentials.

Example for the **disposable** genealogy-a016-test project; replace database/user if configured:

```powershell
$backup = Join-Path $PWD ('backup-' + (Get-Date -Format yyyyMMdd-HHmmss))
New-Item -ItemType Directory -Path $backup
docker compose -p genealogy-a016-test stop api dispatcher worker
docker compose -p genealogy-a016-test exec -T postgres pg_dump -U genealogy -d genealogy -Fc -f /tmp/a016-backup.dump
docker compose -p genealogy-a016-test cp postgres:/tmp/a016-backup.dump "$backup/database.dump"
docker compose -p genealogy-a016-test run --rm --no-deps --user 0 --entrypoint python -v "${backup}:/backup" api -c "import tarfile; t=tarfile.open('/backup/files.tar','x'); t.add('/data/files',arcname='files'); t.close(); t=tarfile.open('/backup/results.tar','x'); t.add('/data/results',arcname='results'); t.close()"
Get-FileHash "$backup/database.dump","$backup/files.tar","$backup/results.tar" -Algorithm SHA256
```

Restore first to a new isolated project/empty volumes, never overwrite the working database: start
only fresh postgres/redis, copy database.dump into postgres container, `pg_restore --exit-on-error
--no-owner -U genealogy -d genealogy /tmp/a016-backup.dump`. Extract only your own hash-verified archives
using Python tarfile's `filter='data'` into the respective new volumes (not arbitrary absolute paths),
with originals/results exactly at configured roots; check ownership uid 10001. Use a fresh queue or
clear only the dedicated restore queue by an explicit operator decision. Start no workers yet.
Run `alembic current`, upgrade only if needed, then `python -m genealogy_api.users revoke-all-sessions`
in the restored API environment: restoring a snapshot must not resurrect previously revoked sessions.
Run authenticated read/integrity checks and compare manifest hashes before resuming writers. Verify
outbox/lease recovery before OCR resumes. A backup is not accepted until this restore drill succeeds.
Redis is transport; PostgreSQL outbox remains the durable intent source. Docker backup/restore was
not executed here; do not mistake these examples for a tested production recovery plan.

For orphan blobs: with all writers stopped and ambiguous transactions resolved, export every
stored_files.storage_key/SHA and artifact_versions reference in a consistent PostgreSQL read-only
transaction. Inventory actual keys/bytes, reject unexpected paths and verify hashes. Classify
referenced-good, referenced-missing/corrupt, and unreferenced; never call an uncertain commit orphan.
Keep the inventory and operator review with the backup. The default action is retain/quarantine a
copy; this task implements no destructive GC. Recheck references after quiescence before any future
explicit cleanup. Preserve original-image pending intents for its existing recovery procedure.

## Acceptance boundary

Backend A can be accepted only against the report's proven checks and unresolved Docker checklist.
The overall service cannot be accepted as a completed genealogy product: tree/kinship,
quality control sample, person-recall threshold and human-reviewed CER/WER remain outstanding.
No 75% accuracy is claimed. Authentication does not itself certify public deployment, historical
data review, edge security, operational recovery or optional OCR engines.
