"""Semantic identity excludes execution telemetry; new artifacts have an explicit version."""

from copy import deepcopy
from functools import lru_cache


def semantic_result(data):
    value = deepcopy(data)
    value.pop("diagnostics", None)
    for review in value.get("reviews", []):
        for field in ("cache_hit", "termination_reason", "priority"):
            review.pop(field, None)
    value["limitations"] = [
        s
        for s in value.get("limitations", [])
        if not s.startswith(("Hybrid reuse statistics:", "Reviewer calls:", "Batch statistics:"))
    ]
    return value


@lru_cache(maxsize=1)
def runtime_implementation_digest():
    from genealogy_extraction.hybrid.hybrid_reuse import implementation_digest

    return implementation_digest()


SEMANTIC_PREVIOUS_IMPLEMENTATIONS = (
    # 00484ba with LF and CRLF source checkouts, respectively.
    "fb3927a0a12801cf62af51a967ad3382cf3decaadb899389589ff1f859a9ca02",
    "44c202a768a4e761a46dadcdec91468367f50c13976280362212d230c78ac4be",
    # e301bf7 with LF and CRLF source checkouts, respectively.
    "d9654a876456c62ef19959e42beec38291b078dd37a58431db3ad0c8ac61b52e",
    "b67ee89203aea6b806f0abe54b11bcc5f13e3442009f8523f5c9643b88dc8d11",
)


def processing_fingerprint(settings, implementation=None):
    import hashlib
    import json

    return hashlib.sha256(
        json.dumps(
            {
                "implementation": implementation or runtime_implementation_digest(),
                "qwen": settings.qwen.model_dump(mode="json"),
                **(
                    {"semantic_version": settings.qwen.semantic_version}
                    if settings.nlp_extraction_mode == "semantic"
                    and settings.qwen.semantic_version != "3.3.8"
                    and implementation is None
                    else {}
                ),
                "mode": settings.nlp_extraction_mode,
                "hybrid": [
                    settings.hybrid_max_reviews,
                    settings.hybrid_min_batch_chars,
                    settings.hybrid_min_batch_units,
                ],
                "model_revision": getattr(settings, "nlp_model_revision", None),
                "reuse": [
                    settings.nlp_hybrid_cache_enabled,
                    settings.nlp_hybrid_memory_enabled,
                    settings.hybrid_max_memory_items,
                    settings.hybrid_max_memory_chars,
                ],
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
