# B-03 / A-01.5: real OCR and structured results

The existing RQ worker and PostgreSQL outbox are reused. No second API or queue is introduced.
The built-in async entry point is `genealogy_api.pipeline:process`. It invokes the separately
installed genealogy-ocr CLI in an owned process tree, then genealogy-extraction off the event loop.
The child's input is a verified temporary copy, never a path into the originals directory.
`OriginalImageService` verifies page/document ownership and source bytes. Each page is processed
sequentially; whole-job and per-page deadlines must include all pages and any model fallback.
Cancellation/timeout kills the owned process tree before temporary files are removed.

## Local setup

From repository root with the backend venv activated:

```powershell
python -m pip install ./examples/genealogy-service/services/recognition ./examples/genealogy-service/services/extraction
python -m pip install --no-deps --no-build-isolation ./examples/genealogy-service/apps/api
```

Apply `alembic upgrade head` from apps/api using the intended local PostgreSQL settings.
Result storage was introduced in `0003_a015`. Use `alembic heads` for the
revision shipped with the current checkout. The root development Compose applies
pending migrations before starting the API. Follow the [deployment guide](../../../infra/README.md)
when updating an existing environment.
0003 adds nullable frozen `processing_jobs.input_version_ids`, immutable `artifact_payloads`
JSON mirrors and a unique automatic attempt/page/kind index. Existing artifacts are preserved;
duplicate legacy automatic page/kind/attempt tuples explicitly block upgrade before changes.
Downgrade is disabled to preserve results. Stop workers before schema upgrades.

Set the same configuration on API/worker/dispatcher (using actual local paths):

```powershell
$env:PROCESSING_ENABLED = 'true'
$env:PROCESSING_HANDLER = 'genealogy_api.pipeline:process'
$env:AUTO_PROCESS_UPLOADS = 'true'
$env:OCR_PYTHON = 'ABSOLUTE_PATH_TO_OCR_ENV/python.exe'
$env:OCR_CATALOG_PATH = 'ABSOLUTE_PATH_TO_TRUSTED_CATALOG.json'
$env:OCR_WEIGHTS_ROOT = 'ABSOLUTE_PATH_TO_LOCAL_WEIGHTS'
$env:OCR_PROFILE = 'real'
$env:RESULT_STORAGE_ROOT = 'SEPARATE_LOCAL_RESULTS_DIRECTORY'
```

Configure the real executable, model hash and parameters in the trusted catalog, as in the
B-01/B-02 guide. API requests cannot supply executable/weights paths. Worker startup validates
catalog, selected profile, local weights and Tesseract availability before consuming work.
The OCR environment needs the installed genealogy-ocr package. The parent needs both packages.
Defaults keep processing and automatic upload processing disabled. No model is downloaded.

Docker Compose retains files_data for originals and adds results_data. API/Worker can write
results, Worker originals stay read-only. Local infra/ocr mounts at /opt/ocr read-only for catalog,
weights. Create this folder and provision the selected Russian model/catalog explicitly.
The local CPU image installs Debian's Tesseract CLI; Windows Tesseract binaries cannot run in
that Linux image. Optional Paddle/EasyOCR/Transformers runtimes need a separate explicit image.
The selected Russian weights remain an external read-only resource, not an automatic SDK download. Compose build context now includes both packages;
.dockerignore excludes histories, secrets, local environments, builds and large model weights.
Docker build/runtime were not available for validation on this host.

Settings added:

| Variable | Default | Meaning |
|---|---|---|
| RESULT_STORAGE_ROOT | /data/results | Separate immutable JSON blob directory; may not overlap originals |
| MAX_RESULT_BYTES | 16777216 | Byte limit per JSON artifact (1 KiB..64 MiB) |
| OCR_PYTHON | python | Interpreter of the isolated installed OCR component |
| OCR_CATALOG_PATH | unset | Trusted explicit profile catalog |
| OCR_WEIGHTS_ROOT | unset | Local models root |
| OCR_PROFILE | unset | Selected alias; no implicit quality routing |
| OCR_PAGE_TIMEOUT_SECONDS | 180 | Owned subprocess-tree timeout |
| ENABLE_LOCAL_CORRECTIONS | false | Deprecated, ignored; authenticated researcher is required |

## Jobs and identifiers

`recognition` runs OCR only; `integration` runs OCR then extraction for available page text;
`extraction` uses frozen stored text/correction versions and does not rerun OCR.
`genealogy` is explicitly unsupported by the built-in handler. Automatic uploads use integration
when this handler is configured; generic existing handlers keep the A-01.4 behavior.
An active document job is serialized as before. New pages trigger a follow-up integration job;
queued extraction keeps its text/page snapshot, rather than silently changing its input.

- source_id is allocated once in Document.source_id if absent, under the document transaction lock.
- document_id/page_id are the existing DB IDs; image_id is a stable opaque alias of page_id.
- job_id/worker attempt_id retain PostgreSQL meaning.
- processing_id binds a worker attempt and page; OCR model attempts remain separate nested IDs.
- artifact_version_id binds worker attempt/page/stage; duplicate publication has the same ID.
- original SHA, temporary effective input SHA, structured OCR Result digest, extraction text digest
  and persisted JSON byte SHA are separate fields with separate meanings.

Job `completed` means that requested stage completed. Job/results/structured responses explicitly
state `pipeline_status=incomplete_module_c`; no genealogy/tree completion is claimed.
Partial OCR page text is retained and may be extracted; any failed/partial page makes the whole
OCR/integration job failed for review, with OCR_PARTIAL/OCR_FAILED safe codes. Outputs remain
readable. A retry creates a new Worker attempt and new versions; earlier results remain intact.

## Immutable publication and recovery

Each raw OCR or extraction result is stored as a versioned envelope: IDs, input version,
source snapshot and typed payload. PostgreSQL artifact_versions owns provenance; artifact_payloads
stores the same structured JSON and prevents UPDATE/DELETE. The separate JsonStorage uses
content-addressed keys, temporary fsynced writes and no-replace hard links. Original image storage
is untouched. API reads verify persisted bytes against SHA and the PostgreSQL mirror.

Publication locks the existing document/job and verifies current execution_token, attempt and
lease before writing and again with database time after flushing, immediately before commit.
Duplicate publication verifies identical content; different content under the same key is 409.
Public API removes internal OCR configuration, diagnostics and traceback/path fields. Original
model results remain stored privately and separately from corrections.

There is no distributed filesystem/PostgreSQL commit. On rollback or ambiguous commit an immutable
blob may remain unreferenced; it is retained, never deleted speculatively. An identical retry can
reuse its bytes. Offline reconciliation may remove only blobs proven unreferenced after all
writers/uncertain transactions have been resolved. No automatic garbage collector is included.
At-least-once delivery is inherited from A-01.4; this is not exactly-once model execution.

## API

All data routes now require a valid Bearer token. Reads allow viewer/researcher; writes require researcher. See [A-01.6 authentication and operations](auth-operations.md). Public deployment still requires TLS and the documented acceptance checks.

- GET /api/v1/documents/{document_id}/results?limit=50&offset=0 — version history, bounded pagination.
- GET /api/v1/documents/{document_id}/results/{version_id} — sanitized typed result and byte hash.
- GET /api/v1/documents/{document_id}/structured — per-page selected extraction, Source/DocumentPage/
  PersonMention/FactAssertion-compatible objects, exact input_version_id and stale state.
- POST /api/v1/documents/{document_id}/results/{version_id}/corrections — append a text correction.
- POST /api/v1/documents/{document_id}/reprocess — freeze selected text versions and queue extraction.

```json
{"correction_id":"local-edit-001","based_on_sha256":"EXACT_64_HEX_FROM_GET_RESULT","text":"Text corrected by the researcher"}
```

Correction requires an authenticated active researcher, a matching base checksum and a text-capable version of this document/page. Author identity comes exclusively from the checked session. No user/role is auto created. The optional deprecated editor_id must match that identity or returns 403. ENABLE_LOCAL_CORRECTIONS is deprecated and cannot bypass or disable the role check. Same correction_id/content returns the same version; reuse with different content is 409.
Existing OCR/correction versions are never edited. Branching corrections remain in history.

```json
{"input_version_ids":["EXACT_PAGE_1_CORRECTION_OR_OCR_VERSION","EXACT_PAGE_2_TEXT_VERSION"]}
```

Reprocess requires one text-capable version for every current document page. These IDs are frozen
in the job transaction; newer corrections do not alter queued input. A structured extraction is
marked stale when newer text exists, while both versions remain accessible. Extraction from a
partial OCR result remains traceable to its exact input, not a claim of accurate recognition.
C-01 automatically updates matching projections and stale flags on publication; ranked proposals are recomputed explicitly through the protected [matching API](matching.md). Further kinship recalculation remains unimplemented.

The platform envelope is versioned separately; accepted shared contracts and lock remain unchanged.
Structured Source/Page/Mention/Fact outputs are validated against current shared JSON Schemas in
tests. Full shared Document/ProcessingJob transport projections are not equated with HTTP DTOs.

## Quality and manual reference registration

No verified real approved references are present; 75% person recall and real CER/WER are not
claimed. The existing benchmark/JiWER evaluator is retained. A reviewer must prepare a real draft
Sample with exact image SHA and a diplomatic transcript, inspect it independently, and compute
`reference_digest` using the existing review-hash command. A manually supplied HumanReview JSON
must contain reviewer_id, checked_at, decision=approved and that exact content_sha256.

```powershell
python -m tests.ocr_benchmark.benchmark review-hash --root LOCAL_DATASET --file samples/newspaper/PAGE.json
python -m experiments.ocr_benchmark.register_reviewed --root LOCAL_DATASET --sample samples/newspaper/PAGE.json --manual-review MANUAL_REVIEW.json --output NEW_REVIEWED_DATASET
```

The registration tool accepts only an existing real draft and exact supplied approval, verifies
image bytes, writes a new dataset, and never generates a reviewer/timestamp/approval or modifies
the input. Local review JSON alone is not authenticated proof of identity; retain human review
records. Nothing was promoted to approved during this implementation. Region references need
separate explicit review. Evaluate only reviewed immutable automatic outputs, before corrections.

For CER/WER, an offline operator can export the exact selected canonical `Result` from the private
recognition blob at `payload["data"]["attempts"][-1]["result"]` into a new benchmark run directory.
Do not evaluate a correction as automatic OCR. Keep the raw image_id/image_sha256 and model digest;
register the same original bytes and image_id in the reviewed dataset. A temporary input path in
the stored request is not a permanent source path: retrieve the original through the document/page
image API and verify its SHA before registration. Public results expose image_id, source IDs and
original SHA, while private model configuration/diagnostics remain excluded. The existing evaluator
then accepts that Result v1.0 and the separately manually reviewed Sample; no metric is fabricated
when there is no eligible approved reference.

The local Linux CPU image uses the [Debian Bookworm Tesseract CLI package](https://packages.debian.org/bookworm/tesseract-ocr).
That image's runtime is distinct from the native Windows 5.5.3 used in the verified chain; Docker
compatibility has not been certified and package/base image digests should be pinned for deployment.
