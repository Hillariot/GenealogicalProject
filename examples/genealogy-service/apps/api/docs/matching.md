# C-01 matching integration

Install the local packages before API startup (Python 3.12+):

~~~powershell
python -m pip install ./examples/genealogy-service/services/extraction ./examples/genealogy-service/services/genealogy
python -m pip install --no-deps --no-build-isolation ./examples/genealogy-service/apps/api
~~~

Apply Alembic head 0005_c015 explicitly with writers stopped, against your intended local database.
The service does not migrate on startup. Readiness requires 0005. Original migrations 0001–0004
are unchanged. Downgrade of matching history is disabled; back up DB and immutable files together.
Dockerfile installs the matching package; Docker build was not available for this delivery.

The structured API now returns genealogy_status=matching_available; pipeline_status remains
incomplete_module_c because kinship/tree stages are future work. Existing raw saved captures keep
their original status values.

There is no Person registry. A card identifies an actual PersonMention. Its person_id may be null;
multiple mentions with an existing person_id remain separate. No ID is inferred from an identical
name. MatchingMention anchors cards; MatchingRecord holds immutable version-specific evidence.

## Routes and permissions

All routes require an active Bearer session from the existing auth API. Catalog visibility is
shared across authenticated viewers/researchers, matching the current backend access policy.

| Method / path | Viewer | Researcher | Behavior |
|---|---|---|---|
| GET /api/v1/mentions/{mention_id} | yes | yes | Source card, facts, normalized values, versions and current flag |
| GET /api/v1/mentions/{mention_id}/matches | yes | yes | Saved ranked proposals, limit 1–100, offset 0–10000 |
| GET /api/v1/matches/{id} | yes | yes | Two versioned cards, explanations, contradictions, decision history |
| GET /api/v1/matches/{id}/revisions | yes | yes | Immutable algorithm history, paginated |
| POST /api/v1/matches/index | no | yes | Explicit idempotent backfill, max 100 pages per call |
| POST /api/v1/matches/search | no | yes | Search all current indexed documents, max 200 detailed comparisons |
| POST /api/v1/mentions/{mention_id}/matches | no | yes | Explicit computation/persistence of archive-to-archive proposals |
| POST /api/v1/matches/{id}/decision | no | yes | confirm/reject the reviewed revision; no merge |

After upgrade, loop POST /matches/index?limit=50, following next_after_page_id until complete=true.
Start without a cursor; do not assume pages uploaded most recently cover the corpus. Backfill
parses saved, integrity-checked B-03 extraction artifacts, including pages with zero mentions.
Search refuses an incomplete pre-existing catalog with HTTP 409. New ResultService publication
updates the page's matching projection in the same transaction. Ordinary GET never ranks/rebuilds.

Free search input example (researcher token in the Authorization header):

~~~json
{"name":"Петров Иван Петрович","variants":["Петровъ Иванъ Петровичъ"],"parts":{"surname":"Петров","given_name":"Иван","patronymic":"Петрович"},"facts":[{"predicate":"birth_date","value":{"precision":"range","earliest":"1858","latest":"1862"}},{"predicate":"birth_place","value":{"precision":"exact","value":"Тула"}},{"predicate":"father","value":{"precision":"exact","value":"Петров Петр Иванович"}}],"limit":20,"offset":0,"min_score":0}
~~~

Optional source_id/document_id filters apply before the candidate budget. Name/parts/variant and
fact values are bounded to 512 characters, at most 8 variants and 20 facts, at most 400 blocking keys.
Additional supported predicates include death_date, document_date, residence, occupation, age and
literal named relatives. No kinship is inferred. Unknowns and alternatives are preserved.
Search offset is 0–199; total counts eligible results inside the bounded pool. truncated=true
means the full posting pool exceeded 200; narrow the query/filters. A low score is a suggestion,
not an identity probability or validated historical match. SQL may visit many common-name
postings even though detailed comparisons are bounded. Large-corpus PostgreSQL plans remain a
required deployment check. Source JSON limits are inherited from the existing result service;
large extraction artifacts can still make indexing costly, and there is no per-user search quota.

Free query data is transient, explicitly marked query_is_archive_record=false. It is never saved
as an archival person or fictitious Person ID; no proposal can be confirmed between a query and
an archival mention. Select an actual result mention, POST its matches route, GET the saved
proposals, review an archive-to-archive pair, then POST its decision. This extra selection makes
both sides of a review refer to actual source occurrences. A technical smoke example can reject
unrelated suggestions; it cannot establish historical identity.

~~~json
{"action":"confirm","revision_id":"ID_FROM_CURRENT_MATCH_DETAIL","reason":"Researcher supplied grounds"}
~~~

reviewer_id is forbidden in the body. The authenticated Principal supplies the reviewer, checked
again against the DB. A mismatched revision or stale proposal returns 409. Each decision keeps
the reviewer, UTC time, action, previous status and exact revision ID. Confirm/reject never edits,
deletes, links or merges source cards. There is no physical-merge endpoint in this stage.

## Versions and concurrency

Pair IDs use canonical mention-ID order. Revisions contain exact record snapshots, algorithm,
normalizer, dictionary and weight fingerprints, scores and evidence. Repeating a computation on
the same pair/data/config produces one revision. Rejection and confirmation persist across all
future rerankings; no automatic reconsideration is enabled, including when new data arrives.
Only a fresh, explicit researcher decision changes status.

Latest selected recognition/correction is the text head. Prefer the newest extraction based on
that text; if none exists, retained old evidence is stale. A late old-text Worker cannot replace
an already indexed extraction of the selected current text. This C selection can differ from the
legacy /structured projection, which reports the last extraction publication even if stale.
OCR correction itself does not invent new mentions: use the existing /reprocess with explicit
input_version_ids, then explicitly refresh matches. B-03 mention IDs depend on extraction input;
a corrected text can create new mention IDs. Old decisions stay attached to old pairs, with no
automatic transfer or identity assignment. Multiple source mentions never collapse into one card.

Search projections store compact text-version references and source metadata. Full OCR text remains
once in its immutable artifact; text_url/extraction_url resolve exact versions. Name values, fact
values, text hashes, citations, spans and dependencies remain in each occurrence snapshot.

Current flags are computed from text/extraction IDs and a source/page/image/archival-metadata
signature. Source snapshots and citations remain unchanged. Metadata edits can mark a card stale;
re-extraction records the updated provenance. Immutable artifacts, cards, records, keys, revisions
and decisions are protected by FK constraints and append-only triggers where applicable.
Page locks in canonical page order serialize projection publication, computation and decisions.
Proposal locks serialize researcher status changes. No matching Worker, periodic loop or
background recalculation has been added. Cross-process locks need real PostgreSQL verification;
SQLite tests do not establish PostgreSQL transaction behavior. Future source-edit routes must
participate in the same locking policy.

## Reproducible demonstration and evidence

Install requirements-test.lock and local packages, then run from the repository root:

~~~powershell
python -m pytest examples/genealogy-service/apps/api/tests/test_matches.py -q
python -m pytest examples/genealogy-service/services/genealogy/tests -q
# Regenerate optional JSON evidence only when explicitly requested:
$env:GENEALOGY_MATCHING_EVIDENCE_DIR='examples/genealogy-service/services/genealogy/benchmarks/c015'
python -m pytest examples/genealogy-service/apps/api/tests/test_matches.py -k 'demonstration or replay or scaling' -q
Remove-Item Env:GENEALOGY_MATCHING_EVIDENCE_DIR
~~~

Tests provision a real authenticated researcher and disposable SQLite DB/storage. They execute
input → search → actual mention → persisted ranked pair → explanation/source/image → confirm
and reject → DB history read. Synthetic assertions and stored real OCR replay are separate.
JSON artifacts in services/genealogy/benchmarks/c015 record actual test output without credentials.
For PostgreSQL set GENEALOGY_TEST_POSTGRES_URL to an explicitly disposable loopback database
whose name ends in _test; each test uses an isolated generated schema. Network is never used by
Git tests. No production DB is selected automatically. PostgreSQL/Redis/Docker were unavailable
in the delivery environment; their tests skip explicitly, rather than substituting SQLite.

The real replay imports the exact saved extraction envelopes from docs/integration/a016/real-chain.json
and verifies the two existing newspaper JPEG hashes. It does not run OCR again. The replayed OCR
records are public projections, not the original raw recognition blobs. Names Хромова Екатерина
Андреевна and Брочкина Анна Мироновна are preselected OCR strings for retrieval smoke checks.
Their transcription and identity have not been verified; archival attribution in the prior capture
is a test fixture. There are no verified cross-document matching labels, 50-person control set,
or kinship labels. Historical Precision/Recall/MRR and overall §§9.2–9.5 acceptance are unverified.
Synthetic metrics at K=1/5 are computed before decisions, include false suggestions and misses,
and do not estimate historical accuracy. Precision@K uses denominator K; MRR uses the returned
ranked list. The synthetic SQL benchmark covers 100/1000 saved mentions with timings and actual
EXPLAIN QUERY PLAN. It does not establish production PostgreSQL throughput.
