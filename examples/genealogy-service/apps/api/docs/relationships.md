# Relationships: C-02.5 / C-02.6

## Contract

The existing authenticated FastAPI exposes `/api/v1/relationships`. Bearer login and
Principal come from A-01.6. Viewers may read; only active researchers may mutate.
No endpoint accepts an authoritative reviewer/author ID or client ConfirmedKinship.

Endpoints are explicitly **matching mention IDs**, never a new Person registry. A C-01
score or confirmed match does not assign a Person ID. Matching decisions version the
input context, but do not manufacture a confirmed identity. There is no physical merge.

* `GET /api/v1/relationships`: `participant_id`, `type`, `status`, `min_confidence`,
  `include_low_confidence`, `include_stale`, `document_id`, `source_id`, `period_from`,
  `period_to`, `limit=20` (1..100), `offset=0` (0..10000). Period bounds are inclusive years
  of a known marriage date/range; undated edges cannot satisfy a period filter.
* `GET /api/v1/relationships/{id}`: graph endpoints, direction, status, origin, confidence,
  computed freshness, latest revision, last reviewed revision, explanations, evidence,
  exact input manifest and links to images/text/extraction.
* `POST /api/v1/relationships/infer`: exactly one of `{ "document_id": "..." }` or
  `{ "mention_ids": ["..."] }`. Runs over complete selected pages, at most 20 pages,
  100 mentions, 2 MB context, 500 hypotheses, 1500 evidence items and a cooperative
  two-second inference budget. Truncation rejects the transaction with 422. Choose a
  smaller page scope for large documents. No archive-wide synchronous operation exists.
* `POST /api/v1/relationships/{id}/decision`: `revision_id`,
  `expected_decision_version`, `request_id`, `action=confirm|reject`, optional `reason`.
  A safe retry returns its original receipt. Reusing a key for different content,
  changing an old revision, or a conflicting decision returns 409. Stale evidence
  requires explicit refresh. The body must not contain reviewer_id.
* `POST /api/v1/relationships/manual`: `request_id`, `subject_mention_id`,
  `object_mention_id`, `relationship` (C-02 RelationshipSpec), nonblank `assertion`,
  optional `comment`, optional `source_page_id` belonging to an endpoint.
  A source page selects verified extraction citations; it accepts no arbitrary URL,
  page/version pair, quote or author claim. Without a page the statement is explicitly
  uncited manual research and does not seed automatic ConfirmedKinship.
* `GET /api/v1/relationships/{id}/history`: separately paginated revisions and decisions,
  `limit=20` (1..100), `offset=0` (0..10000), exact totals and per-revision freshness.

All response shapes appear in the application's generated OpenAPI. Existing frontend
structured/scan/text URLs remain usable. No UI or shared DevBridge contract was changed.
`source_endpoint -> target_endpoint` is parent to child / adoptive parent to adopted child.
Spouse and sibling endpoints are sorted, symmetric, and queries by either endpoint read
one edge. Biological/adoptive qualifiers remain distinct. Marriage event keys preserve
separate source events. A new extraction of identical source coordinates/quote preserves
its event key; changed/ambiguous source anchors get a new event, without transferring a
human decision. Manual repeated marriages need distinct event IDs (request ID is fallback).

Confidence is a heuristic score, not confirmation. Null manual confidence is not 100%.
Default publication threshold is 35; weak proposals are saved and explicitly retrievable.
Confirmed edges always bypass confidence filters. Manual decisions remain visible without
inventing an automatic score. By default only stale **proposed** edges are hidden; human
confirmed/rejected status is retained. `result` is the immutable algorithm/manual snapshot;
top-level `status`, `freshness` and `reviewed_revision_id` describe the present review state.
For confirmed edges, top-level `relationship`/parentage/adoption_basis retain the reviewed
semantics, including dates. A new algorithm's differing qualifiers stay in `result.relationship`.
`reviewed_relationship`, `reviewed_source_refs` and `reviewed_evidence_current` make old
reviewed evidence explicit; confirmation does not imply that a new revision was reviewed.

## Storage and concurrency

Migration `0006_c025_relationships` follows `0005_c015`. Six tables share platform metadata:
relation_proposals, relation_runs, relation_revisions, relation_evidence,
relation_dependencies, relation_decisions. Manual edges use origin=manual plus author FK;
no redundant Person, Source, MarriageEvent or second auth store is created.
The event key and full historical date live in the edge/revision respectively.

Run manifests include exact text/extraction IDs, structured correction IDs, source metadata
signatures, mention IDs, relevant matching decisions and consumed confirmed relation decisions.
They also version the review catalog for the complete document-stage result, including an
analysis producing zero proposals. A newly reviewed parent can make the overall stage stale
while direct evidence on an existing edge stays current. Derived sibling evidence explicitly
depends on the confirmed parent decisions it actually consumed.

The algorithm uses validated artifact DTOs and overlays the existing StructuredReviewService
projection. Original OCR/extraction payloads are untouched. Source metadata mismatches require
re-extraction. Per-page refs are checked and hydrated from their own immutable inputs.
No GET runs inference or rebuilds the matching index. GET computes freshness by comparing
stored manifests with current database metadata. List reads cap the scope at 1000 candidate
edges, cache freshness per run and only hydrate paginated results; narrow filters if over budget.

Document IDs, then page IDs, then proposals/users are locked consistently. PostgreSQL row locks
serialize runs and decisions. SQLite uses BEGIN IMMEDIATE for these mutations. Publication
checks the DB-clock lease/fencing token both before computation and after flushed writes;
expired/obsolete attempts roll back all relationship writes. Unique constraints prevent repeated
pairs/events/revisions/decision versions/request keys. Revisions, evidence, dependencies, runs
and decisions reject UPDATE/DELETE via database triggers. Edge provenance is immutable;
only explicit decision status/version may change. Downgrade raises instead of deleting history.

A new computation never edits human status or an earlier revision. A rejected edge cannot
become confirmed through automatic inference. A new automatic revision has its own fingerprint
and still shows the revision actually reviewed. ConfirmedKinship is built only from an actual
latest confirm decision joined to its exact reviewed revision, with verified current sources,
real user FK, timestamp and decision basis. Proposed outputs never seed their own inference.

## Worker and automatic processing

`AUTO_RELATIONSHIP_INFERENCE=true` is the default from EXT-06; explicit false retains the
manual analysis mode. Processing still requires a configured/enabled trusted handler and
OCR profile. Manual bounded POST /infer works with processing disabled. Built-in OCR -> extraction -> matching projection
continues into relationship inference, using the same processing job/outbox/Worker context.
This includes explicit `kind=recognition` and page OCR reprocessing. Successful page
artifacts are published independently. Incomplete/oversized contexts use existing complete-page
mention scopes; a page exceeding C-02 limits keeps its extraction and produces a safe
`RELATIONSHIPS_PARTIAL` job failure. Document-wide freshness is not claimed for page-only runs.
Other trusted handlers returning stage=extraction are chained by the existing Worker as well.
Explicit kind=genealogy dispatches the C-stage handler through the same Worker. No OCR
configuration is needed with `PROCESSING_HANDLER=genealogy_api.relationship_pipeline:process`
for genealogy-only jobs; recognition/extraction require their actual configured handler.

OCR corrections enqueue extraction; structured/relationship decisions enqueue genealogy in the
same input/decision transaction. Active jobs coalesce/reuse the existing outbox or retain a
rerun intent. A queued genealogy job can promote to extraction on a new text correction.
Explicitly frozen extraction inputs remain frozen and receive a follow-up when necessary.
Algorithm publication itself never enqueues another analysis, preventing an output feedback loop.
An explicitly retained rerun intent also survives a failed worker. Automatic text correction
jobs may freeze the available pages of an incomplete document; manual full-document extraction
requests retain the original all-pages validation. See [EXT-06](extraction-pipeline.md).
After a successful relationships stage, tree construction remains pending.
Existing pipeline_status remains incomplete_module_c, and structured adds relationships_status,
relationships_url and tree_status=pending. No completed full genealogy tree is claimed.

## Disposable PostgreSQL validation (opt in)

Use a separate local PostgreSQL database, never production or a shared user database. This
session did not install PostgreSQL. Once PostgreSQL is available, an administrator may create
an empty disposable `genealogy_c02_test` database and grant its test role schema creation.
The test fixture rejects remote hosts and database names not ending in `_test`; each case gets
its own generated schema and removes only that schema afterward. Do not put credentials in Git.

From the repository root in PowerShell, with the existing test dependencies installed:

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH='src;examples/genealogy-service/apps/api/src;examples/genealogy-service/services/genealogy/src;examples/genealogy-service/services/extraction/src;examples/genealogy-service/services/recognition/src'
# Supply the real disposable test URL locally; avoid recording its password in shell history.
$env:GENEALOGY_TEST_POSTGRES_URL='postgresql+psycopg://TEST_ROLE@127.0.0.1:5432/genealogy_c02_test'
python -m pytest examples/genealogy-service/apps/api/tests/test_relationships.py examples/genealogy-service/apps/api/tests/test_database.py -q
# Entire Backend and C-01 regression against the same disposable DB:
python -m pytest examples/genealogy-service/apps/api/tests -q
Remove-Item Env:GENEALOGY_TEST_POSTGRES_URL
```

`test_real_postgresql_multiprocess_races` uses independent spawned processes for duplicate
inference and competing decisions. The same guarded fixture covers fresh/repeat migration,
0005 -> head preservation, constraints, immutable history, source links and Worker fences.
A green SQLite run or emitted PostgreSQL migration SQL does not certify PostgreSQL execution.
Real Redis/fork/Docker restart is also separate from in-memory fakeredis/lease recovery tests.

## End-to-end call

Use POST /api/v1/auth/login to obtain the existing Bearer token. Given an extracted document:

```http
POST /api/v1/relationships/infer
Authorization: Bearer <token>
Content-Type: application/json

{"document_id":"<real-document-id>"}
```

Read one returned ID through GET /relationships/{id}. Follow its authenticated source_refs
image_url/text_url/extraction_url. Submit the actual current revision and decision version:

```http
POST /api/v1/relationships/<id>/decision
Authorization: Bearer <token>
Content-Type: application/json

{"revision_id":"<returned-revision-id>","expected_decision_version":0,
 "request_id":"research-review-001","action":"confirm","reason":"Checked the cited source"}
```

Read /history, correct a structured fact using its existing optimistic revision, run /infer
again, then verify a new relation revision alongside the original confirmed decision.
Automated reproducible examples are test_inference_sources_replay_and_graph,
test_structured_fact_reprocess_retains_decision_and_old_revision and
 test_confirmed_kinship_uses_real_decisions_and_cited_inputs.


## C-02.7 / C-02.8 review UI and acceptance

The existing Web workspace now consumes these endpoints at `/relationships`,
`/relationships/:id` and `/mentions/:id`; the document card links to its filtered list.
No Person registry is implied by these occurrence endpoints.

The existing list additionally accepts `q` (casefolded participant label/ID/quote search,
max 200), `sort=id|confidence_desc|confidence_asc|newest` (stable ID tie break), and
`include_rejected=true` (API compatibility default). The UI explicitly sends false for
its normal view; `status=rejected` remains an explicit history/rejection filter.
`RelationList.publication_threshold` reports the effective display threshold.
`RELATIONSHIP_PUBLICATION_THRESHOLD` optionally overrides the validated 0..100 display
threshold; unset uses the existing inference configuration default 35. This setting
never changes generation, scores, decisions or stored revisions. Generation applies
syntactic/provenance/resource eligibility, with **no score cutoff**: every emitted
proposal, including score zero, is persisted. `include_low_confidence=true` bypasses the
default display threshold; explicit min_confidence still applies to proposed outputs.
Confirmed edges and manual assertions bypass confidence filtering.

List freshness, sources, reviewed revisions and decisions are batch-loaded. A single
GET has a 1000 candidate-edge / 2000 unique dependency-page read budget; otherwise it
returns 422 requiring narrower filters. Constant SELECT count is tested across one
and four independently computed runs (13 SELECTs for the measured unreviewed cases).
Search/freshness filtering precedes pagination; no client-only page filtering is used.
GET never rebuilds the index or performs inference.

`GET /api/v1/mentions?q=&document_id=&limit=20&offset=0` is a read-only paginated picker
over the existing matching_records/current matching_pages projection. It reuses the
C-01 mention card shape, not a new identity store. Search is a literal escaped substring
of the stored name or an exact mention ID (PostgreSQL case-insensitive; SQLite's built-in
case folding is limited for Cyrillic). Viewers may read it; no anonymous access.
Researcher can explicitly invoke the existing bounded POST /matches/index to prepare
missing projections without inferring any relationship. Manual additions therefore do
not require an automatic proposal. The UI indexes 50 pages per explicit click.

Manual claims use the prior append-only policy. Read-only validate_family diagnostics
now warn about contradictory claims among up to 1000 confirmed neighboring edges.
Warnings are stored in `result.warnings`; neither the supplied claim nor prior decisions
are destroyed. This is a bounded local diagnostic, not global consistency certification.
Non-marriage dates/periods remain literal comments: RelationshipSpec currently models
a formal event date only for spouse. Expanding that domain contract needs A/B agreement.

The UI displays human status independently of freshness and reviewed revision/current
algorithm revision. Source buttons derive authenticated routes from IDs, use the existing
ApiClient/ScanViewer Blob lifecycle and exact OCR version. Returned arbitrary source URLs
never receive the token. Decisions send revision_id/expected_decision_version/request_id;
409 preserves the reason and requires explicit refresh/review, without automatic retry
or success state. Uncertain transport retries reuse the same request ID/content.

The delivery runs genuine PostgreSQL migrations/transactions/constraints/concurrent
processes/fencing/history tests on the user's dedicated loopback test DB. Exact results,
skips and server-restart limitations are recorded in C-02.7-C-02.8-report.md. Prior text
above saying PostgreSQL was unavailable describes the earlier C-02.5/6 session only.
