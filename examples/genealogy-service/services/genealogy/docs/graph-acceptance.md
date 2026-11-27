# C-04.6: offline technical and independent acceptance checks

`genealogy_matching.graph_evaluation` is an offline evaluation module. Runtime graph,
C-01 and C-02 never import it. It consumes separately held customer reference data;
there is no reference-map parameter in build_graph or infer_relationships. Do not store
customer gold data/images in Git. Synthetic unit data verify arithmetic only.

## Two different conclusions

Technical C-04 readiness is assessed with graph/matching/inference/search regression,
real Backend DTO contracts, serialization, connected scale tests and wheel imports.
Customer acceptance requires independent real images, >=50 distinct labelled people,
an approved tree and occurrence-to-person map, complete pre-review automatic outputs,
and externally reviewed evidence of independence and a pre-reference freeze.
Without those inputs, run the CLI without a manifest: all official criteria are
NOT_EVALUATED and counts are null. No synthetic historical reference is generated.

```powershell
python -m genealogy_matching.graph_evaluation --output missing.json --markdown missing.md
python -m genealogy_matching.graph_evaluation --manifest private/manifest.json --output result.json --markdown result.md
```

## Export before any corrections or identity confirmation

1. Freeze versions of OCR/extraction/C-01/C-02/C-04 and the Git SHA, exact material bytes,
   all config/weights/limits, generation_threshold=0, display_threshold (normally 35),
   the fixed rules_version/normalization, and the complete run/document set. Retain
   zero-result runs and all low scores; a display-filtered list cannot be evaluated.
2. Obtain MatchingDataset from existing from_extraction/from_artifact. Export using
   automatic_people(dataset_id, datasets); this only copies existing B occurrences,
   never searches the reference. Preserve versions/checksums, quotes and spans.
3. Export every original C-02 InferenceResult. automatic_predictions(dataset_id,
   results, manifest) validates full models/config/algorithm, rejects truncation,
   preserves every proposal and never accepts a reference map. Review decisions
   cannot be retrospectively used to remove incorrect proposals.
4. Keep reference/map in a separate offline evaluation folder after freezing outputs.
   Reference and IdentityMap use the existing C-02.8 schemas: reference.people,
   reference.relationships, split=final, approval_reference; map.mention_to_person,
   independent approval reference. These IDs are evaluative, not registry IDs.
5. Final reference/map must be supplied/approved by the customer. An agent-created
   test fixture cannot become an independent sample by setting approval flags.
   Frozen manifests/checksums are evidence of bytes, not evidence of provenance,
   prior chronology, complete corpus membership, real photos or customer approval.

## Manifest

EvaluationManifest.model_json_schema() is the exact local schema. Required fields:

- dataset_id; code_revision (exact 40-character Git SHA); algorithm_versions with C-01/C-02/C-04/OCR/extraction (include Git SHA in
  these version strings or freeze_reference); configuration with C-01/C-02/C-04/OCR/extraction stage sections and every parameter,
  generation_threshold=0, display_threshold and C-02 equal to each run's complete
  InferenceConfig; config_sha256 = relationships.models.digest(configuration).
- frozen_before_reference_access, freeze_reference identifying external freeze proof;
  independent_customer_sample, independence_reference, real_document_images,
  reference_tree_confirmed, split (development/tuning/final).
- rules_version = c046-distinct-people-and-c028-edges-1; normalization is the exact
  constant exposed by the module. Agreement must precede seeing the gold answers.
- files: exactly one people/predictions/reference/identity_map entry; >=1 image,
  OCR text, extraction envelope and inference entry for official evaluation. Each
  entry has role/path/sha256, and OCR/extraction/inference also artifact_id.
  Paths must be unique, relative and remain inside the manifest directory, including
  resolved symlinks. Duplicate artifact IDs per role are rejected.

people is PeopleSnapshot JSON containing the actual MatchingDataset tuple and
before_human_review/complete flags. predictions is existing C-02.8 Predictions JSON.
input_sha256 = manifest.input_sha256: deterministic SHA of the image/ocr/extraction
FileRecord list in its frozen order, excluding prediction/reference/map/inference
files to avoid circular hashes. config_sha256 is the full evaluation pipeline config
hash; each InferenceResult separately retains its actual C-02 config checksum.

OCR files contain exact UTF-8 OCR text bytes; their hashes equal TextVersion.sha256.
Extraction files contain the **original stored envelope bytes**, not a reserialized
public ArtifactRead DTO. The existing adapter explicitly distinguishes the stored
SHA from the public projection. Envelope stage/schema/artifact/document/page/input
IDs and actual from_extraction reconstruction must match the people snapshot.
This prevents adding reference-only people to a validly hashed output snapshot.
Existing authoritative export must supply retained bytes; no new storage is added.

inference files contain original InferenceResult JSON (one frozen run each). The CLI
reconstructs all automatic predictions and compares exact rows, ignoring row order;
missing/extra/reviewed/changed-score proposals fail validation even if an edited
prediction file has a new valid SHA. The manifest's complete original run set must
still be checked externally; removing a whole run and rewriting all freeze evidence
cannot be detected using self-asserted JSON alone.

The CLI verifies every file SHA before evaluation and includes manifest SHA and full
manifest in JSON. It cannot overwrite inputs or use the same JSON/Markdown output.
Outputs use atomic replace, no network/DB. Invalid input returns CLI error (exit 2),
not a successful acceptance; absent input produces NOT_EVALUATED.

## Metrics and diagnostic policy

Detection counts distinct reference IDs mapped from actual extracted mention IDs,
not gold names, number of OCR occurrences, graph nodes or confirmed Person registry
records. Gold-only mentions are never counted; aliases count once. 38/50 passes,
37/50 fails. More generally require 4*correct >= 3*reference_count (ceil threshold).
This is end-to-end occurrence coverage, not proof of automatic entity resolution.
Report raw OCR text-version/mention/fact counts separately; OCR CER/WER need an
independent transcription and remain unmeasured here.

Relationship precision reuses C-02.8 evaluate/key. Count unique automatic semantic
edges, including confidence=0 and unmapped endpoints. Manual rows are excluded and
reported. Any reviewed automatic row invalidates acceptance. All automatic endpoints
must exist in extraction output. Direction of parent/adoptive_parent matters;
spouse/sibling are symmetric. Biological/unknown and explicit-adoption/foster/unknown
qualifiers are distinct. Alias mentions deduplicate by the offline identity map.
Repeated marriages are one semantic spouse relation for this fixed metric; event
accuracy is separate and cannot be inferred from precision. This does not collapse
historical events in the working graph.

PASS requires >0 edges and 4*correct > 3*automatic. Exactly 0.75 and independent empty
output FAIL. Unapproved/development/tuning/contaminated/incomplete inputs cannot
receive an official PASS. Type/direction/qualifier/unmapped/unsupported diagnostics
are counted separately. JSON is deterministic; Markdown summarizes the same report.

## Technical coverage and remaining Backend work

Existing test_graph.py covers graph/identity/status/C-03 contracts; test_graph_scale.py
covers traversal, corrections, dependencies, races, preservation and independent
branches; test_graph_history.py covers sources, quotes, checksums, immutable revision
records and authoritative provenance. test_graph_acceptance.py adds combined offline
serialization/paged traversal/reanalysis; test_graph_evaluation.py validates evaluator
arithmetic, gates, B extraction and original C-02 run binding.

benchmarks/graph_acceptance.py reuses existing synthetic factories/measurement helper.
Two connected 1000-node structures contain cycles, one a closed chain and another
branching family with marriage/adoption events. It measures prep/build/index/full/
all-page/rebuild, checks exact coverage/no duplicates and stable snapshots, records
hardware/Python/config/limits. tracemalloc measures additional Python allocations,
not RSS. Timing includes tracing overhead and can include other local test load;
measurements are not production SLA or empirical genealogical accuracy.

Production requires an authorized Backend consistent read/as-of adapter, a complete
original-run exporter, per-document ACL, exact artifact retention, atomic source/head
CAS and an agreed durable GraphRevision writer with restart/crash/concurrency tests.
See graph-history-storage-proposal.md; no new table/migration/HTTP/UI is necessary for
the independent library, and no such Backend changes are performed in C-04.6.
