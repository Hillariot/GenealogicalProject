# A-01.6 verification evidence

`native-stack.json` records genuine loopback HTTP → PostgreSQL → Redis → separate dispatcher/Worker → Tesseract → extraction → immutable filesystem/PostgreSQL results. It also records API restart and pg_dump/restore into a new isolated database with copied original/result storage and rejection of a restored revoked session. This is native Windows + WSL Redis, **not Docker/Linux Worker certification**. No mock OCR, Redis emulator or generated transcript was used in that chain. The two selected newspaper fragments produce 16 proposed mentions and no supported explicit event facts; no accuracy metric is inferred.

`real-chain.json` is the unchanged public API capture from the final Backend test using real Redis. Source archive labels in that test are fixtures, not verified archive attribution. Checksums are in `verification.json`. Passwords, bearer tokens, private process logs, raw configuration/paths, database dumps and weights are not deliverables.

`verification.json` preserves exact suite counts, intermediate regressions and the full-root WinError 5 plus its successful 29-case repeat. The failed full root run is not called green. The final full Backend is green; the old Worker recovery test also passed three independent times on actual Redis. `branches.json` is a read-only snapshot with no fetch; ancestry is not semantic-compatibility proof.

Configuration, account provisioning, shared-catalog permissions, migration/backup/restore and precise isolated Docker follow-up commands: `examples/genealogy-service/apps/api/docs/auth-operations.md`. Root deliverable: `A-01.6-report.md`. Local test data under .verification and .devbridge is intentionally ignored.
