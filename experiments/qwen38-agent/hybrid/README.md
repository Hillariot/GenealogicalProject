# Hybrid Qwen NLP — experimental v3

Checkpoint: 2026-12-05

> **Historical experiment, not the service runtime.** The original checkpoint is
> `03dbd27e4b7bcf7f885374d7a63f2377b2478e28`. Reproduce the offline tests
> from a detached checkout of that exact commit, with its own extraction and
> recognition source directories on `PYTHONPATH`. The current service uses
> the packaged `genealogy_extraction.hybrid` implementation and a newer
> Qwen reviewer interface; do not combine this standalone prototype with the
> current service modules.
>
> With the extraction/recognition test dependencies and pytest installed:
>
> ```bash
> git worktree add --detach ../hybrid-checkpoint 03dbd27e4b7bcf7f885374d7a63f2377b2478e28
> cd ../hybrid-checkpoint
> service="$PWD/examples/genealogy-service/services"
> experiment="$PWD/experiments/qwen38-agent"
> PYTHONPATH="$service/extraction/src:$service/recognition/src:$experiment:$experiment/hybrid" \
>   python -m pytest -q "$experiment/hybrid"
> ```

## Architecture

- Existing QwenExtractor and ExtractionResult contracts.
- Improved newspaper extraction prompt.
- Selective supplementary Reviewer.
- Conservative mention merging.
- Detection of possible institution prefixes in names.
- Independent batch records and evidence validation.
- Single-record fallback.

## Model configuration

- Model: Qwen3.8-27B, UD-IQ3_XXS.
- Context: 4096 tokens.
- Maximum output: 2048 tokens.
- Temperature: 0.
- Parallel requests: 1.

## Benchmark: short newspaper document

| Metric | Original | Hybrid v2 | Hybrid v3 |
|---|---:|---:|---:|
| Mentions | 9 | 9 | 9 |
| Generation requests | 4 | 4 | 2 |
| Seconds | 80.13 | 84.58 | 104.65 |

## Benchmark: long newspaper document

| Metric | Original | Hybrid v2 | Hybrid v3 |
|---|---:|---:|---:|
| Mentions | 3 | 6 | 6 |
| Generation requests | 64 | 64 | 21 |
| Seconds | 552.60 | 649.91 | 472.16 |
| Historical records | 64 | 64 | 64 |

Hybrid v3 reduced processing time by 27.35%
compared with Hybrid v2 on the long document.

All 15 multi-record batch requests succeeded.
57 units were accepted from batch responses.
One invalid unit was recovered through fallback.
One unresolved source fragment remained for manual review.

## Offline tests

16 tests passed using Python 3.14.
No model requests are required.

Install the existing extraction and recognition dependencies.
Add both service source directories and this directory
to PYTHONPATH.

Run unittest discovery with pattern test_hybrid*.py
in the hybrid directory.

## Limitations

- Experimental implementation, not deployed to production.
- Native OCR and validated structured newspaper records are supported by later checkpoints;
  an observer still disables batching.
- Short documents may be slower in batch mode.
- Semantic omissions may pass evidence validation.
- Reviewer does not automatically replace existing names.
- Reviewer budget defaults to four calls.
- Overall processing deadlines are not enforced.
- Persistent caching and contextual memory were added after this checkpoint;
  see [reuse report and configuration](REUSE-report.md).
- The configured model alias remains qwen3-8b.
- General extraction accuracy and relationship quality
  require additional testing.

No Central, Edge, OCR or Qwen deployment changes
are included in this checkpoint.

## Final experimental checkpoint — v3.2

Added:
- Adaptive selection of single-record and batch modes.
- Native OCR line batching with validated parent blocks.
- Independent column scopes and geometry checks.
- Preservation of source offsets and OCR locations.
- 29 passing offline regression tests.

Default adaptive thresholds:
- At least 1000 source characters.
- At least 8 batch-eligible units.

### Native OCR benchmark

| Metric | Hybrid v2 | Hybrid v3.2 |
|---|---:|---:|
| Mentions | 7 | 7 |
| Historical records | 8 | 8 |
| OCR locations | 14 | 14 |
| Generation requests | 11 | 7 |
| Seconds | 195.31 | 186.75 |

Mention offsets, record IDs, locations and accepted facts
matched between both modes.

The benchmark used synthetic OCR input and the actual
Qwen3.8-27B model with forced batch mode.
One source fragment was withheld for manual review.
Some proposed facts were rejected by evidence validation.

### Remaining limitations

- Validated `request.structure` supports batching; see [structured OCR report](STRUCTURE-report.md).
- Complex or uncertain OCR scopes are not batched.
- Hybrid uses one record selection for batch planning and inference, including structural
  validation and manual-review exclusions.
- Production deadlines require verification.
- General genealogical extraction accuracy is not established.
- Persistent caching and contextual memory are now available as opt-in features;
  see [reuse report and configuration](REUSE-report.md).

Experimental feature development is complete for this checkpoint.
Further changes should address concrete integration blockers.

No production deployment changes are included.

## Persistent reuse and document context

The single-record, v3 and adaptive extractors accept `reuse=HybridReuseSettings(...)`.
Both features default to disabled. To process successive pages with shared context,
use `extract_document(page_requests, user_id=authenticated_user_id)` with the complete
document snapshot; pages are sorted by their unique `page_number`.
`extract(request, user_id=...)` creates a fresh session for one page and its record units.
User identity must come from the trusted caller, not from document text.

Add the parent `experiments/qwen38-agent` directory to `PYTHONPATH`, alongside this
directory and the existing extraction/recognition service source directories.
See [REUSE-report.md](REUSE-report.md) for all settings, invalidation and test commands.

## Structured newspaper batching

`HybridV3Extractor` and `AdaptiveHybridExtractor` accept validated `request.structure`.
Explicit candidate membership keeps multiline and linked fragments in one record.
Records within one unambiguous OCR column/block and heading scope may share a batch.
Cross-area linked records and records lacking reliable geometry use single-record inference.
Invalid structure and manual-review fragments are withheld. Existing evidence verification,
source offsets, record identifiers and OCR locations apply in both modes.

Adaptive thresholds and model/server configuration remain as documented above.
Document-specific prompt guidance is shared by single-record and batch inference.
See [STRUCTURE-report.md](STRUCTURE-report.md) for behavior, validation and limitations.
