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

No main database Alembic migration is necessary. Creating the dedicated schema
is an explicit maintenance operation. Do not initialize the schema with
production genealogy credentials. The command does not download the archive.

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
