# Local snapshot search

The optional PostgreSQL provider implements the existing OpenList search and
revision contracts. It stores immutable snapshot metadata, the decoded UTF-8
wikitext and its SHA-256 for each visible revision, and an index for each mainspace
page's latest revision. No local genealogy entities are created by indexing.

The full-text GIN index uses the simple PostgreSQL dictionary and normalized
names, name variants, date tokens, places and other extracted fields. Names,
dates (including uncertainty) and places are also stored as structured JSON.
The existing candidate refinement still validates relevance using the original
revision. Exact archived hits pin snapshot, page and revision. Pagination
rejects cursors when the active snapshot changes.
Cancelled API reads never return successful candidates; a dispatched, read-only
PostgreSQL operation may run until its configured statement timeout.

## Maintenance

Use the `local-index` package extra and a dedicated PostgreSQL database or an
isolated `openlist_*` schema. The maintenance credential must have write access
to that schema. The API only requires read access. Set `OPENLIST_LOCAL_DSN`
and optionally `OPENLIST_LOCAL_SCHEMA` (default `openlist_index`) in the local
maintenance environment.

```text
python -m genealogy_openlist.local_cli initialize
python -m genealogy_openlist.local_cli ingest approved.xml --snapshot-id example-2023 --captured-at 2023-03-01T00:00:00Z --sha256 <verified-decompressed-xml-sha256>
python -m genealogy_openlist.local_cli activate example-2023
```

Ingest reads a supplied, already decompressed XML file sequentially. DTDs and
entity declarations are prohibited. No wikitext templates are executed, and no
media or referenced archives are fetched. Snapshot metadata may record the
archive URL and declared license separately from the site's text license.
Import is transactional, batched and inactive until explicit activation.
A hash mismatch, malformed input or database error rolls back the new snapshot.
To restore the previous snapshot, activate its identifier again. Existing
snapshots stay intact.

The index itself uses dedicated schema initialization. Creating that schema
is an explicit maintenance operation. Do not initialize the schema with
production genealogy credentials. The command does not download the archive.

## Application modes

The existing API is disabled by default. With explicit configuration
`OPENLIST_ENABLED=true`, select one of:

| `OPENLIST_SOURCE_MODE` | Candidate retrieval | Known record |
|---|---|---|
| `remote` (default) | Standard MediaWiki search when available | Live API |
| `local` | Active PostgreSQL snapshot | Archived revision only |
| `hybrid` | Active PostgreSQL snapshot | Pinned archive or explicit live API read |

Local and hybrid modes need `OPENLIST_LOCAL_DSN` and may use
`OPENLIST_LOCAL_SCHEMA`. Remote and hybrid modes retain the existing
identifying User-Agent and bounded HTTP request settings. An archived candidate
pins its snapshot and revision; opening it never queries the live API.
The Web comparison has a separate current-revision check. If the live lookup
fails with a transient outage or access restriction, a local card may be
shown with an archive warning. A changed live revision does not replace the
displayed archive without a new comparison.

The application's migration `0018_openlist_snapshot` adds a nullable
`openlist_reviews.snapshot_id` column. Existing reviews retain their live
revision semantics. An archived decision must pin the verified snapshot and
content hash (Web supplies both). The importer reads the exact archived
snapshot; a live decision still requires verification of the currently
published revision. A fallback archive cannot satisfy that live verification.
The receipt and extraction artifact retain exact provenance.

For rollout, apply the additive main database migration before starting
the updated API. Existing production settings preserve remote behavior.
No archive schema is created by application startup. Roll back the active
local index by activating the prior snapshot. For an application rollback,
disable OpenList first and retain the additive review column and existing
snapshots; a destructive database downgrade is disabled to preserve archival
decisions. Use the approved backup/restore procedure if a schema rollback is
necessary.

## Synthetic resource measurement

The isolated PostgreSQL 18 test with 300 synthetic pages and one revision per
page measured 156,049 XML bytes, 917,504 PostgreSQL table/index bytes, 2.855
seconds to build, 0.029 seconds for one ten-hit search including connection
setup, and 1,115,080 bytes of Python traced peak allocation. It does not estimate PostgreSQL server
memory or operating-system cache. Real archives contain longer records and
revision history. Before authorized mass ingestion, measure an approved sample,
disk/WAL requirements, parser coverage, full-history throughput and concurrent
query latency. Large imports currently use one staging transaction and may
require substantial WAL and disk capacity.

The source site declares CC BY-SA 3.0 for text. Archive declarations such as
WikiTeam or MEMOru CC BY-SA 4.0 remain separate, with the snapshot's rights
marked unverified. An archived revision may be outdated. Bulk acquisition,
refresh operations and distribution require independently established rights
and applicable source-access arrangements.
