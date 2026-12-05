# Hybrid Qwen NLP — experimental v3

Checkpoint: 2026-12-05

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
- Batch mode is limited to unstructured newspaper text.
- Batch mode is disabled when OCR fragments,
  structured layout or an observer are present.
- Short documents may be slower in batch mode.
- Semantic omissions may pass evidence validation.
- Reviewer does not automatically replace existing names.
- Reviewer budget defaults to four calls.
- Overall processing deadlines are not enforced.
- Persistent caching and contextual memory are not integrated.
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

- Extended request.structure keeps the existing single-record mode.
- Complex or uncertain OCR scopes are not batched.
- Structured newspaper diagnostics revealed differences
  between structured_units and record_units review behavior.
- Production deadlines require verification.
- General genealogical extraction accuracy is not established.
- Persistent caching and contextual memory are deferred.

Experimental feature development is complete for this checkpoint.
Further changes should address concrete integration blockers.

No production deployment changes are included.
