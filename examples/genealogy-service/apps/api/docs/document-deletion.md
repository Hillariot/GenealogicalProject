# FIX-02 — Document deletion

DELETE /api/v1/documents/{document_id} requires the existing active researcher role and, for
cookie credentials, X-CSRF-Token. The catalogue confirmation dialog is the user-facing entry.
The authenticated shared catalogue has no per-uploader owner ACL; any active researcher can delete.

A successful 200 is {document_id, deleted: true, cleanup_pending: boolean}. Repeating a completed
deletion returns 200 with the current cleanup state. An unknown ID returns 404; a viewer gets 403
and an anonymous caller 401. Responses retain private/no-store and expose no filesystem paths.
A confirmed deletion is irreversible in the application.

## Transaction and provenance

The API locks the selected document, its pages and candidate file metadata in a fixed order.
SQLite uses an explicit no-op writer lock; PostgreSQL uses row locks. It derives exact sets of
pages, artifacts, attempts, deliveries, search projections and document-local mention history.
Document-owned rows and dependent match suggestions are removed explicitly in FK-safe order;
there is no broad cascade, disabled foreign-key checking or global orphan cleanup.

Migration 0009_fix02_deletion keeps all existing UPDATE immutability guards. DELETE from retained
ledgers requires exact (table, row) entries in document_purge_scope, created only inside the
authorized transaction and removed before commit. An audit receipt records only document ID,
actor ID and timestamp; a database trigger prevents reusing a deleted document ID.
The receipt and cleanup journal are technical bookkeeping, not retained source/OCR payloads.
Direct ledger mutation outside that exact deletion scope stays forbidden.

Other documents, their mention identities, facts, artifact bytes and shared files remain intact.
Match suggestions tied to removed occurrences are unlinked; counterpart occurrence/fact records
are preserved. A shared file is eligible only when its last DB reference disappears.
A bounded relationship run/evidence shared with surviving document scopes is ambiguous: return
409 and roll back the entire deletion. The API does not automatically rewrite shared genealogical
provenance. Such a document must remain until its shared relationships are explicitly resolved.

## Workers and files

Queued and running jobs/attempts/outbox rows for the selected document are removed in the same
transaction. Claim, heartbeat, finish and result publication use the same document lock and
existing lease fencing. A stale Redis delivery becomes a no-op. An already executing worker loses
its lease; the existing heartbeat/process cleanup cancels its work. It cannot publish a result or
recreate the document. Source publication also checks/locks the document before writing a blob.
In-flight model computation or downloads can take until their existing cancellation/timeout or
stream close; deletion does not signal unrelated OS processes or flush any Redis queue.

Only after commit are exact unreferenced originals and JSON blobs removed. Keys are validated
through the existing storage adapters, and bytes/hash/size are checked before unlink. No client
filename or recursive filesystem delete is used. Result publication and cleanup share per-key
locks; file metadata locking serializes concurrent deletion of shared originals.

A pending_file_deletions row persists before any unlink. Missing files are idempotent; unavailable
roots, corrupt bytes, invalid keys, permission errors or an open Windows handle keep the intent
for retry. The document stays deleted and the response/UI explicitly reports cleanup_pending.
A failed DB transaction leaves all source/result bytes untouched.

The existing dispatcher retries bounded batches of these already-authorized intents before
dispatching jobs. With no running dispatcher, an operator can invoke the existing-environment CLI
`python -m genealogy_api.document_cleanup` (one bounded batch), or repeat the document DELETE.
Neither action scans unrelated blobs. Persistent cleanup failures require operator investigation;
they are not evidence of completed physical erasure.

## Deployment and verification

No production action was performed. Before deploying this version, take a coordinated verified
backup and stop API/worker/dispatcher writers. Apply `alembic upgrade head` in the target backend
environment; document deletion requires 0009_fix02_deletion or a later revision. Downgrade is disabled because deletion cannot
be reversed safely. Start mutually compatible API/worker/dispatcher and frontend versions.
Readiness compares the deployed head. Verify the application DB role can use the new bookkeeping
tables and trigger function if deployment uses a separate migration role.

Keep FIX-01 HTTPS HttpOnly/Secure/SameSite and same-origin CSRF settings. If the external Nginx
configuration restricts methods, permit DELETE for the existing API location while retaining auth
and CSRF headers. No Nginx configuration is present in this repository; review it separately.
The catalogue arrow uses the existing /documents/{id} route with #ocr; title links keep their
original card route. Missing or unfinished OCR uses existing document/error/processing views.

Tests use only disposable SQLite or explicitly opted-in loopback PostgreSQL *_test databases,
temporary files and synthetic handlers. PostgreSQL/real Redis/Docker/real OCR checks remain
separate from SQLite and mocked-inference evidence.
