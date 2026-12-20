# Archive search API (C-03.6)

`POST /api/v1/archive-search` is the combined archive search HTTP entry point.
It uses the existing FastAPI application, immutable ResultService and C-03.5
PostgreSQL adapter. Active viewers and researchers share read access to the archive.
Anonymous, expired or revoked sessions receive 401.

## Incomplete words (DOC-UX-01)

`POST /api/v1/archive-search/words` exposes the existing C-03.3 prefix engine:

```json
{"text": "Петр", "limit": 20, "include_stale": false}
```

The last word is a prefix of at least three normalized characters; preceding words
are complete tokens. Examples: `Петр` finds `Петровъ` and `Петрович`; `Иван Петр`
requires `Иван` as well. Optional filters: `document_id`, `source_id`, `document_type`.
Use the returned `next_cursor` for continuation with the same parameters. This endpoint
returns the existing C-03.3 `FullTextResult`, not combined genealogical relevance.
The original combined endpoint, its scoring, fuzzy name variants and structured facts
remain unchanged. Date/place/kinship criteria use that combined endpoint.

Both endpoints use request-scoped access, a 65,536-byte request bound, verified original
quotes, bounded candidate retrieval and existing PostgreSQL indexes. SQLite returns 503;
there is no unbounded fallback scan. The frontend displays existing scores as low (<50),
medium (50..<80) or high (>=80) correspondence. This is never an identity probability.

## Request

Send JSON with `Content-Type: application/json` and either the Bearer Authorization
header or the existing browser session cookie and `X-CSRF-Token` header. Source
links contain resource identifiers.

```json
{
  "name": {
    "surname": "Петров",
    "given_name": "Иван",
    "alternative_spellings": ["Петровъ Иванъ"],
    "matching_mode": "fuzzy"
  },
  "text": {"text": "объявление", "matching_mode": "normal"},
  "dates": [{
    "semantic": "birth",
    "date": {"precision": "range", "earliest": "1857", "latest": "1863"},
    "requirement": "preferred"
  }],
  "places": [{"semantic": "birth", "value": "Тула", "requirement": "preferred"}],
  "sources": [{"field": "document_type", "value": "metric_book"}],
  "include_proposed_relationships": false,
  "include_stale": false,
  "conflict_policy": "allow_alternatives",
  "sort": "score_desc",
  "limit": 20
}
```

Use `name.full_name` or separate name components. Names support exact/normal/fuzzy
and up to eight alternative spellings. Text supports normal/exact, including the
existing quoted phrase semantics; arbitrary fuzzy OCR text is rejected. The
original OCR spelling is preserved in the response.

Dates support exact (year/month/day), approximate, range or explicit unknown;
calendar is unknown/julian/gregorian. Approximate uses the existing ±3 years.
Invalid dates and reversed ranges are rejected. Semantics: birth/death/document/
event. A publication date is never substituted for a person's birth date.
Places support birth/residence/death/event/document. No geocoder is called.

`relatives` takes `{ "role": "parent", "mention_id": "real-mention-id",
"requirement": "required" }`. Roles: parent/child/spouse/sibling/adoptive_parent/
adoptive_child. `parentage=biological` is supported for parent/child. Only current,
confirmed C-02 relations support a strict relative filter. Proposed relationships
can be requested with `include_proposed_relationships=true`; they remain uncertain
and cannot satisfy a required kinship criterion. Rejected and stale relationships
never prove kinship. Search does not infer new edges.

Sources filter by document_id/source_id/document_type or archive metadata
(`field=archive`, `archive_key=fond`, `value=...`). Document types: newspaper,
metric_book, revision_list, other. Malformed resource IDs receive 422; well-formed
but nonexistent explicit document/source/relative IDs receive 404.

Name, text and sources default to required. Dates, places and relatives default
to preferred: missing data is not exclusion or a negative fact. Set
`requirement=required` for a strict filter. `conflict_policy=reject` rejects
conflicting required criteria; `allow_alternatives` preserves alternative facts.

## Response and pagination

The exact schema is generated from FastAPI into `apps/web/src/api/openapi.json`.
Each `items[]` contains:

- `hit_id`: stable source/version/occurrence identity, independent of score.
- `evidence`: existing C-03.1 SearchHit, including document/page/source IDs,
  optional mention ID and original_name, kind, original quote, Unicode offsets,
  text/extraction version IDs and digests, archive_description and protected URLs.
- `evidence.region`: a checked rectangle only when the complete quoted span equals
  a unique native fragment in the cited OCR version. Otherwise null. Corrected
  text does not inherit geometry from its parent OCR.
- `relevance`: C-03.5 score, algorithm/configuration version, positive/negative/
  missing/uncertain factors. This score is not C-01 confidence or proof of identity.
- Original `facts` and selected read-only C-02 `relationships` with their provenance.
- `document_url`: existing UI `/documents/{document_id}`;
  `document_api_url`: existing protected document card;
  `extraction_url`: the exact protected extraction artifact, when present.
- `match_review`: explicit navigation state and explanation, never a decision.

The response also includes `next_cursor`, `has_more`, `matched_in_pool`, examined
pages/candidates, candidate_budget, truncated/truncation_reasons, scope, ordering,
configuration/pool digests, algorithm_version and accepted parameters.

Only `sort=score_desc` is supported: score descending, then source/document/page/
text version/mention/span. Other sorts receive 422 rather than reordering only an
already paginated slice. This retains C-03.5's stable bounded-pool ranking.

Repeat the same criteria with the returned `cursor`. Limit may change (1..100).
The cursor continues only the disclosed ranked pool; it does not visit candidates
outside a truncated pool. `matched_in_pool` is not a corpus-wide total.
`has_more=false` can coexist with `truncated=true`: narrow criteria in that case.
Changes to query/configuration/evidence/PostgreSQL visibility return 409; restart
without the cursor. Even unrelated database writes may invalidate the conservative
snapshot token. The main search uses one REPEATABLE READ, READ ONLY transaction.
Reference checks and immutable geometry hydration use separate bounded read-only
transactions and do not change ranking or source versions.

## Existing C-01 review workflow

`match_review.can_decide_hit` is always false. A search query is not a real second
person and an OCR occurrence is not a confirmed match.

For an extracted mention, `state=mention_pair_review`, `mention_url` and
`matches_url` lead to the existing C-01 operations:

1. GET `/api/v1/mentions/{mention_id}/matches` to select a real existing pair.
2. GET `/api/v1/matches/{match_id}` to inspect both mentions, sources, freshness,
   current revision and prior decisions.
3. POST `/api/v1/matches/{match_id}/decision` with
   `{ "action": "confirm", "revision_id": "the-reviewed-revision-id" }` (or reject).

C-01 checks the revision, current evidence and active researcher at decision time.
Stale/conflicting revisions receive 409. Decision history and merge_performed=false
are provided by C-01. Search never creates a pair merely to offer a button.
If no pair exists, explicit existing POST `/api/v1/mentions/{mention_id}/matches`
may generate bounded C-01 proposals; the researcher then inspects an actual pair.
This refresh is never triggered by search.

OCR-only: `state=ocr_only`, no mention/matches URL, no direct decision. Open the
source document and follow existing extraction/review operations to obtain real
mentions before pair review. This API does not invent a person or an extraction.
Noncurrent mention evidence uses `state=stale_evidence`; refresh and inspect current
C-01 data explicitly before deciding.

## Errors and budgets

All errors retain the existing `{ "error": "..." }` envelope. HTTP 400: malformed
Content-Length; 401: invalid session; 403: failed cookie CSRF check; 404: explicit resource missing;
409: changed snapshot or inconsistent indexed evidence; 413: body above 65,536
actual bytes (including chunked requests); 422: invalid criteria/cursor or exceeded
search analysis budget; 503: unavailable/unmigrated PostgreSQL, SQL timeout or
15-second outer async deadline. Storage integrity errors keep existing Backend
statuses. Internal SQL, paths and exception payloads are not returned.

Search uses C-03.5's default bounds: 30 candidate pages, 500 hits, 1,000 relationship
edges, 16 MB analyzed input, 1 MB engine response, 10 seconds engine budget,
5-second SQL statement timeout. Enriched HTTP JSON is capped at 2 MB.
No request can change these budgets. Time limits are cooperative for synchronous
work, not a hard CPU preemption guarantee. There is no full-corpus COUNT, OCR,
backfill, repair, inference, automatic match creation or merge in the search path.

## Generating OpenAPI and verification

Use the existing `apps/web/scripts/export_openapi.py` with the current API/search/
genealogy/extraction/recognition source directories on PYTHONPATH. It constructs
the existing app without a server and writes deterministic OpenAPI atomically.
Public `/docs` and `/openapi.json` remain disabled by existing policy.
No generated file is edited by hand. This Backend-only change adds no frontend
ApiClient method or UI; source images continue to use ApiClient.image with an
Authorization header and a blob response.

Run the new `apps/api/tests/test_archive_search.py`, all existing Backend tests,
C-03 PostgreSQL integration, C-01/C-02/C-03 offline suites and Ruff. Real PostgreSQL
uses the existing guarded GENEALOGY_TEST_POSTGRES_URL, loopback *_test only, fresh
random migration schemas and fixture cleanup. SQLite does not substitute for FTS.
