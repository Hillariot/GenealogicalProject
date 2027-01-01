# Semantic 4.3 — experimental neural-primary relation extraction

This opt-in revision is built on the corrected 4.2 checkpoint. Installed default
and all earlier engine versions stay unchanged. Start a newly pinned job using
`QWEN__SEMANTIC_VERSION=4.3` only after review/acceptance; do not resume an older
projection under the new publication policy.

1. A bounded source window has occurrence IDs and exact source offsets. The
   additional name index scans dictionary-known given names independently of
   kinship keywords; it never merges people by a short name.
2. A primary extraction call receives the source and its addresses **without
   the deterministic relationship catalogue**. It proposes typed, directly
   stated assertions with exact source citations. Existing deterministic hints
   that the model did not propose are offered only in a subsequent bounded
   primary hint pass; they are not facts.
3. An independent Review call sees the complete bounded source, exact quote,
   participants, direction and type of every proposed relationship. No new or
   hinted relationship (including pair dates) is published without that explicit
   Review confirmation. The old CPU/primary-only recovery path cannot publish it.
   The exact checked relation tuple is persisted and revalidated on reconstruction.
4. Novel relations do not need to match a positive grammar template. Structural
   checks protect distinct local IDs, exact original spans, source continuity,
   role ambiguity and explicit contradictory direction/type, missing documents,
   question/negation, unrelated witness/collateral roles, explicit pretense,
   unspecified household or family association and uncompleted marriage status
   (engagement), graph cycles and date consistency. Explicit rejections and unconfirmed hints do not authorize a
   relationship. The previous grammar remains a source of hints/clear negative
   evidence and of date/identity checks, not a sufficient publication decision.
5. Discovery returns an explicit proposal array; truncation, missing output or
   context exhaustion split only an unfinished window at a safe sentence boundary.
   A reference-bearing child list is not deliberately detached from its antecedent.
   Input caps adapt to the smallest configured context; physical tokenization
   still enforces the real model/context budget. Prior successfully reviewed
   windows remain durable.

`compare_semantic.py` now records the candidate engine in its frozen manifest;
its default candidate is 4.3 and `--candidate-version 4.2` explicitly retains the
old candidate behavior. Do not mix result directories across versions. The
three baseline pins and their engines are unchanged. Blind documents and gold
were not used for development. No production modification or deployment.

## Limits

The new contract transfers semantic decisions to two distinct inference calls,
not to two necessarily different model weights. If both misinterpret a novel
assertion, an exact source citation alone cannot prove its semantics. The hard
vetoes are intentionally conservative and cannot cover every possible wording.
No claim of accuracy, precision, recall or real model performance follows from
synthetic fixtures; require the frozen blind Nemotron evaluation (recall ≥90%,
precision ≥98%, F1 ≥94% and relationship category thresholds) before release.
Rare/unknown names, ambiguous pronouns and references across source windows may
remain unresolved; a source reference is never fabricated. The independent
Reviewer and optional hint pass raise inference demand versus a single-pass
CPU-led catalogue. Model timing and real GPU load must be measured externally.
