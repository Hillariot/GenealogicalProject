# A-01.3: original image storage and document API

This extends the existing backend and A-01.2 tables; 0001_a012 is unchanged.
PDF sources additionally require migration `0016_pdf_sources` described below.
The storage stage creates no recognition result. Optional processing uses the existing
outbox and configured handler. All document/image reads require an authenticated viewer
or researcher; uploads require researcher. See [operations](auth-operations.md) for sign-in.

## Start and examples

From examples/genealogy-service/infra, copy .env.example to .env once:

```powershell
docker compose up --build -d
docker compose exec api alembic upgrade head
curl.exe -H "Authorization: Bearer $token" -X POST http://localhost:8000/api/v1/documents -F "file=@C:/scans/page.jpg" -F "kind=metric_book" -F "title=Historical document" -F "repository=Archive" -F "fond=123" -F "inventory=2" -F "archive_file=45a" -F "archive_sheet=2 verso"
```

For direct Python launch from apps/api, set FILE_STORAGE_ROOT to a dedicated directory such as
$PWD/.files (ignored by this module's .gitignore), configure POSTGRES_*, install requirements.lock,
install the package with --no-deps --no-build-isolation, apply Alembic, then launch the existing
uvicorn factory. Internal `app.openapi()` includes typed multipart inputs and response schemas; public documentation URLs return 404.

| Route | Behavior |
|---|---|
| POST /api/v1/documents | Multipart file plus metadata; persists document, first page, file metadata and archive; returns 201 with IDs |
| POST /api/v1/documents/{document_id}/pages | Multipart file, required page_number and optional sheet/scan; returns 201 or 409 for duplicate number |
| GET /api/v1/documents | limit (1..100, default 20), offset (>=0), optional kind; returns items/total/limit/offset |
| GET /api/v1/documents/{document_id} | Card, archival description, pages and file metadata |
| GET /api/v1/documents/{document_id}/pages | Ordered pages with file IDs, digest and image URL |
| GET /api/v1/documents/{document_id}/pages/{page_id}/image | Original bytes with inferred MIME, Content-Length, digest ETag and nosniff |

Create fields: file (required), kind (newspaper, metric_book, revision_list, other), title and/or
description (at least one nonblank), optional page_number (default 1), repository, fond, inventory,
archive_file (archival case number, distinct from multipart file), archive_sheet, scan_number and
source_description. Archive fields retain textual notations; omitted fields may be NULL. Title is
limited to 1000 characters; descriptions and archival fields to 4000. Unknown/duplicate fields
are rejected. Original bytes and Unicode metadata, including prereform characters, are retained.
User filenames are checked for an allowed extension but never used for storage paths or download
names. Declared MIME is untrusted. Allowed extensions: .png, .jpg, .jpeg, .tif, .tiff, .webp, .bmp
(case insensitive). Signature, Pillow verify and full load must succeed, and decoded format must
match the extension (jpg/jpeg and tif/tiff are aliases). JPEG, PNG, single-frame classic TIFF,
WebP and BMP are accepted. Empty, damaged, undecodable and renamed files receive Russian errors
and leave no document/page/file metadata or OCR jobs. Temporary staged bytes are discarded on rejection. Multi-frame TIFF/APNG are rejected; upload separate scans as separate pages. No image
is rotated, normalized, converted or re-encoded. GET returns exact bytes including original metadata.

Errors use the existing JSON error envelope. 400: malformed multipart; 404: missing document/page
or page belonging to another document; 408: upload timeout; 409: duplicate page; 413: request/file
or image dimensions too large; 415: unsupported format/content type or multiple frames; 422:
damaged image/invalid metadata; 503: storage failure, missing retained object or digest mismatch.
Unexpected DB errors are sanitized 500 responses. A successful 201 means persistence, not OCR.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| FILE_STORAGE_ROOT | /data/files | Trusted, dedicated, server-owned storage root; Compose fixes this to the existing files_data mount |
| MAX_UPLOAD_BYTES | 33554432 | Per-file byte limit (32 MiB) |
| MAX_IMAGE_PIXELS | 25000000 | Maximum decoded pixels, checked before decoding |
| MAX_IMAGE_DIMENSION | 20000 | Maximum width or height |
| VERIFY_FILE_INTEGRITY_ON_READ | true | Verify SHA-256 before returning the opened stream; size is always checked |
| MAX_CONCURRENT_UPLOADS | 2 | Limit multipart parsing/validation/upload concurrency per API process |
| UPLOAD_TIMEOUT_SECONDS | 60 | Request upload deadline; does not forcibly kill a native image decoder thread |

Actual ASGI request bytes are limited to MAX_UPLOAD_BYTES + 65536 for multipart metadata, even
without or with false Content-Length. Multipart allows one file, at most 14 fields, and 16 KiB per
field. File copying uses 64 KiB chunks; the parser spools large uploads to temporary disk. File
validation runs off the event loop with bounded dimensions/pixels and strict decode checks.
CORS permits GET and POST for the existing configured origins. Images use generated download names,
private/no-store caching and do not expose storage paths. Stable image URLs always contain both IDs.

## Storage protocol and transaction boundary

FileStorage is independent of SQLAlchemy/B/C. LocalFileStorage implements stage, publish, complete,
discard and verified open. Keys are opaque 32-digit lowercase hex, unrelated to user filenames.
Paths, separators, drives, symlinks and junctions are rejected; only regular files are served.
The storage root and its ancestors must not be symlinks/junctions and must not have untrusted local
OS writers. Original files are created with private permissions where supported. No anonymous deletion or overwrite API exists. Researcher-only document deletion is described below. Process/user filesystem access remains an OS administration responsibility.

1. Copy into an exclusive .staging file on the same filesystem, enforce size, fsync and fully
   validate JPEG/PNG/TIFF/WebP/BMP without changing bytes. Re-read saved bytes to calculate size/SHA-256 and compare them with a streaming input digest.
2. Persist an atomic, fsynced .pending intent containing the generated file ID and checksum.
3. Begin a DB transaction, acquire a PostgreSQL per-upload advisory transaction lock, insert
   metadata/page/document/archive. Existing-document page additions also lock the parent row.
4. Publish using an atomic no-overwrite hardlink and remove the staging name. No replace fallback.
5. Commit PostgreSQL, then retire the intent. A filesystem without same-filesystem hardlinks fails
   safely with 503. Linux directory entries are fsynced; Windows does not expose portable directory fsync.

Ordinary validation, write, publication or definitively failed commit errors roll back DB records
and clean owned staged/published files. Compensation first forces READ COMMITTED isolation, acquires the same PostgreSQL advisory
lock and checks the primary DB. This waits for an in-flight COMMIT to finish before interpreting
an absent row; a premature absence check could otherwise delete a successfully committed original.
Cancellation cleanup is shielded. An uncertain committed row, unavailable confirmation DB or cleanup
failure retains the original plus pending intent. A post-commit intent cleanup error does not turn a
successful upload into a false failure. Uploaded rows never deliberately point to uncommitted blobs.

There is no distributed atomic commit between the filesystem and PostgreSQL. Power loss/process
crash can leave private staging files or published orphan objects plus intents. Intent records make
these cases discoverable; no automatic destructive garbage collector is implemented. To reconcile,
quiesce uploads, back up the root, acquire the intent's upload lock, check its file_id/key on the
primary DB and verify bytes/hash. Retain committed originals. Only after authoritative absence and
no active transaction may an operator remove an orphan. Do not delete objects merely because a
client received 500 or because a pending intent is old. Idempotent retries and an audited reaper
are follow-up design work; blind client retries after uncertain acknowledgements can duplicate a
logical document. This is a recoverable retention bias, not a claim of cross-system crash atomicity.

## B/C and A-01.4

OriginalImageService.open(document_id, page_id) returns OpenedOriginal(metadata, binary stream).
Future Worker/B code owns closing this stream and can use the same FileStorage abstraction; it
never accepts a client path. HTTP uses a streaming response that closes descriptors on success or
disconnect and verifies the same descriptor it streams. No B/C imports or network APIs are needed.

REST DocumentRead/PageRead are persistence DTOs, not invented complete JSON-contract payloads.
Their IDs match existing records; image_url can be mapped to DocumentPage.image_reference by a
future agreed adapter. Existing Document/Source contracts require original_text and uncertain dates
not produced here. No fake empty OCR results, Source records or job completion are returned.
Existing A-01.2 stored_file rows with arbitrary legacy storage keys are retained unchanged and
are not reinterpreted as filesystem paths; importing such assets needs an explicit trusted adapter.

Committed upload dispatch, durable outbox and idempotency are now implemented in A-01.4/A-01.5. Authenticated roles protect metadata, upload and image access in A-01.6. Per-user quotas, edge/TLS configuration and deployment hardening still require operator work; see [authentication and backup/restore](auth-operations.md).

## Verification

Run python -m pytest -q from apps/api. Existing A-01.1/A-01.2 tests remain. New tests exercise real
filesystem writes/readback/hardlinks/retention plus SQLite and explicitly configured real PostgreSQL.
Set GENEALOGY_TEST_POSTGRES_URL to a disposable loopback database ending in _test to enable PG
cases (see database.md). Fault injection tests are labeled as injected write/commit/ack failures;
they do not claim that an actual full disk or network partition was reproduced. SQLite skips PG
locking cases. The symlink test skips if Windows denies symlink creation; traversal tests still run.
A fresh storage/app instance is tested against retained data, not a Docker/container restart.

Reference behavior: Pillow Image.open/verify/load and decompression limits:
https://pillow.readthedocs.io/en/stable/reference/Image.html.


## FIX-02 deletion

Researcher-only DELETE /api/v1/documents/{id} removes an explicitly confirmed document and its
scoped data, fences background work, and durably retries eligible file cleanup. Cookie clients
require X-CSRF-Token. See [deletion semantics and migration](document-deletion.md).


## PDF (DOC-UX-01)

Both document creation and page addition also accept `.pdf` (case insensitive).
The original PDF is retained byte for byte with a digest; each rendered PNG becomes
an ordinary document page consumed by the existing OCR queue. `page_number` is the
first number; all following pages are numbered consecutively in PDF order. Archive
sheet/scan metadata applies only to the first imported page, with no invented foliation.
Creation returns all pages. Addition preserves the existing `PageRead` response (first
added page); refresh `GET /documents/{id}/pages` for the whole imported sequence.
`PageRead.pdf_original_url` is an additive optional field. Its protected download is
`GET /documents/{id}/pages/{page_id}/pdf`; ordinary image/original URLs return the PNG.
The original PDF downloads as an attachment, with digest verification, nosniff and
private/no-store caching. Source and images use the same document access policy.

Install the updated API requirements and apply `alembic upgrade head` before use.
Migration `0016_pdf_sources` adds a nullable indexed reference from pages to the shared
PDF source in `stored_files`. Existing pages retain NULL; destructive downgrade is disabled.
Document deletion includes the PDF, retaining any file still referenced by another page.
No production environment, deployment settings or OCR/NLP models are changed.

| Setting | Default | Meaning |
|---|---|---|
| MAX_UPLOAD_BYTES | 33554432 | Original PDF/file byte bound |
| MAX_PDF_PAGES | 50 | Pages per PDF upload |
| MAX_IMAGE_PIXELS | 25000000 | Pixels per rendered page, checked before rendering |
| MAX_IMAGE_DIMENSION | 20000 | Maximum rendered width or height |
| MAX_PDF_TOTAL_PIXELS | 100000000 | Total rendered pixels per PDF |
| PDF_RENDER_DPI | 200 | Raster resolution (72..300); no silent downsampling |
| PDF_RENDER_TIMEOUT_SECONDS | 45 | Native renderer subprocess deadline |
| MAX_CONCURRENT_UPLOADS | 2 | Concurrent uploads per API process, including rasterization |

Password-protected/encrypted PDFs are rejected with Russian guidance to export an
unprotected copy. Empty, damaged, non-PDF content and unsupported page geometry are
rejected before publishing. Limits return 413; invalid/protected documents and renderer
timeouts return 422 with an action suggestion. A renderer process failure returns 503.
PDFium may repair some readable malformed PDFs; unparseable PDFs are rejected.
All pages, the retained source and the automatic queue entry publish in one database
transaction using existing file intents, locks and compensation. No partially imported
PDF becomes visible on an ordinary validation/publication/commit failure. The existing
uncertain-commit retention policy still applies; inspect the catalogue before a blind retry.
Temporary input and PNGs are removed after the renderer finishes or is killed on timeout.
Pixels, page count, bytes and time are bounded; this is not an OS memory/security sandbox.

Dependency: [pypdfium2 5.15.2](https://pypi.org/project/pypdfium2/5.15.2/), PDFium rendering
bindings. [PDFium is not thread-safe](https://pypdfium2.readthedocs.io/en/stable/python_api.html);
therefore each PDF renders in its own bounded subprocess, never concurrently on API threads.
No new OCR/NLP pipeline is introduced. Existing images retain exact bytes and existing behavior.
