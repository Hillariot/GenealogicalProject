# Semantic v3.3.4

The failing production path `parents.0.1` identifies the second reference in
the first parent row. The original model value is unavailable. The strict wire
contract rejects unknown or noninteger references before grounding starts,
therefore a single such row previously discarded the entire response.

The new recovery first validates the complete person table and the envelope.
An exact decimal spelling of a unique existing integer ID can be normalized.
Other references are excluded, with only their field and position retained.
The reduced response is strictly validated again and passed to the existing
identity, grounding and projection machinery. A rejected reference leaves the
window partial and contributes zero coverage. Large initial invalid windows
still use the existing bounded recovery partition.

The durable ledger retains the partial projection on the rejected row. A new
explicit retry epoch can reprocess that window, with the sanitized relation
error path in the prompt. A replacement must retain the previously confirmed
mentions and assertions; otherwise the prior partial projection is retained.
The same epoch cannot automatically repeat a completed invalid generation.
Existing lease and budget guards and v3.3.2/v3.3.3 journal keys remain supported.
No database migration is needed. The standalone, non-durable extractor also
grounds valid rows but explicit retry epochs are a Worker-backed feature.

## Offline replay

Median of three mock HTTP trials on the prior annotated 5,183/10,672-character
fixtures. The generation payloads are frozen or synthetic corrections.

| Fixture | Initial coverage | Final coverage | Final links P / R | Initial calls | Retry calls | Initial wall |
|---|---:|---:|---:|---:|---:|---:|
| 5,183 | 3,902 | 5,183 | 100% / 90.625% | 6 | 1 | 0.410 s |
| 10,672 | 10,672 | 10,672 | 100% / 100% | 1 | 0 | 0.434 s |

The short replay retained all 84 previously grounded facts and returned 95
facts after correction. The long replay returned 205 facts and 101 links.
The short fixture's failed response in this replay has no useful person
table; the separate partial-response regression verifies that a birth fact
from an invalid relation response survives retries.

Live model quality and a 300-second production time target require a new
authorized model run. No production service or private artifacts were changed.
