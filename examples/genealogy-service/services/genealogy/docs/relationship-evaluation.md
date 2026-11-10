# C-02.8: offline relationship evaluation

Run `python -m genealogy_matching.relationship_evaluation --predictions auto.json --reference reference.json --identity-map map.json --output evaluation.json` with the installed genealogy-matching package. No server, network or database is used. The reference/map files are evaluation inputs only; no inference module imports this tool. Do not put approved customer data in Git.

Freeze the full automatic `RelationRun.result.proposals` **before any review**, the input bytes, algorithm version and complete configuration before accessing the final reference. Do not export the default UI list: it filters low scores, stale inputs and rejected decisions, and has a bounded scope. Export the entire agreed run set including low scores and zero-result runs; reject truncated runs. The adapter preparing this offline file must translate each proposal's `subject.mention_id`/`object.mention_id` to `subject_id`/`object_id`, preserving its `relationship`, score, ID and original automatic/proposed state (`decision_version=0`). Never export manually corrected latest API results as automatic snapshots. `generation_threshold=0` describes the existing algorithm's lack of a score cut; syntactic eligibility and resource limits still apply. `display_threshold` records the separately frozen publication setting (default 35).

`auto.json` has fields:

```json
{
  "dataset_id": "customer-final-v1",
  "algorithm_version": "family-inference-0.1",
  "config_sha256": "<64 lowercase hex from the frozen config>",
  "input_sha256": "<64 lowercase hex from the frozen input manifest>",
  "generation_threshold": 0,
  "display_threshold": 35,
  "before_human_review": true,
  "includes_low_confidence": true,
  "complete": true,
  "reference_map_used_in_inference": false,
  "tuned_on_final_sample": false,
  "proposals": [{
    "id": "automatic-id", "subject_id": "mention-parent", "object_id": "mention-child",
    "relationship": {"kind": "parent", "parentage": "unknown"},
    "origin": "automatic", "status": "proposed", "decision_version": 0,
    "confidence_percent": 20
  }]
}
```

`reference.json`: `dataset_id`, `split` (`tuning`, `test`, `final`), `approved`, `approval_reference`, `people` (unique reference person IDs), `relationships` (each has `subject_id`, `object_id`, `relationship`). `map.json`: same `dataset_id`, `approved`, `approval_reference`, `mention_to_person` dictionary. Approval references identify the external agreed review; flags and hashes alone do not prove approval or independent provenance. Final acceptance also needs the customer's real historical documents/tree, approved identity mapping and at least 50 distinct reference people. No such corpus is bundled or fabricated here.

Rules `c028-edge-precision-1`:

* Numerator: correct unique semantic automatic edges. Denominator: all eligible unique automatic edges, including zero/low scores and unmapped proposals (the latter count as incorrect/unresolved).
* Parent/adoptive-parent direction is preserved; encode child→parent as parent→child before evaluation. spouse/sibling sort endpoints and are never counted twice. Deduplication also collapses aliases in the approved map.
* Biological, unknown, explicit adoption and foster terms remain distinct. Marriage event/date recall is not part of this edge metric; repeated events are reported by the application, not multiplied in this metric. Agree these rules before freezing the final corpus.
* Manual/confirmed/rejected/reviewed rows are excluded and counted separately. Complete pre-review automatic snapshots are required. Any reviewed automatic row invalidates official acceptance (NOT_EVALUATED), so exclusions cannot retrospectively hide rejected mistakes.
* Official PASS requires an externally approved final corpus/map, >=50 people, >0 automatic edges and precision **strictly >0.75**. Exactly 0.75 fails. Empty output never passes. Unapproved/test/tuning samples are NOT_EVALUATED for §9.3, even if synthetic diagnostic precision is 1.0.
* Recall, person coverage, raw/unique proposal counts, missing mappings, thresholds, versions and all three input-file SHA-256 hashes accompany precision. Output is atomic and cannot overwrite an input.

Keep tuning, development tests and the final corpus separate. Weights/threshold changes after final evaluation invalidate independence. Synthetic tests in `tests/test_relationship_evaluation.py` verify evaluator arithmetic and gates only; they are not historical measurements. Approved historical §9.3 status for this delivery: **NOT_EVALUATED**.
