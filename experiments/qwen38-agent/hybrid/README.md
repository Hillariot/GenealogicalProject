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
