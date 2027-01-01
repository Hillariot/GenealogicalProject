"""Semantic identity excludes execution telemetry; new artifacts have an explicit version."""

from copy import deepcopy
from functools import lru_cache


def semantic_result(data):
    value = deepcopy(data)
    value.pop("diagnostics", None)
    for review in value.get("reviews", []):
        for field in ("cache_hit", "termination_reason", "priority"):
            review.pop(field, None)
        state = review.get("semantic_window") or {}
        if state.get("v4_revision") in {4, 5, 6, 7, 8}:
            # Delivery order, hardware timing and retry costs are not evidence.
            counts = state.get("v4_counts", {})
            for key in list(counts):
                if key.endswith("_ms") or key in {
                    "restored",
                    "generation_calls",
                    "prompt_tokens",
                    "completion_tokens",
                    "review_calls",
                }:
                    counts.pop(key)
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


# Baseline 6fe821b, LF and CRLF. Preserve both the batch and legacy namespaces.
PRE_42 = (
    "110f84dc3a7e8657fe2c2df2f5a3ae57ca769259eaf49ecf33fc876c7c6d73c4",
    "8aeec9e6887e738d7a824f94c7928fae64fa6ad936832a5e4ed013fbabf27852",
)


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

    from genealogy_extraction.semantic_v41 import enabled

    return hashlib.sha256(
        json.dumps(
            {
                "implementation": implementation or runtime_implementation_digest(),
                "qwen": settings.qwen.model_dump(mode="json"),
                **(
                    {"batch_revision": {"4.2": 7, "4.3": 8}.get(settings.qwen.semantic_version, 6)}
                    if settings.nlp_extraction_mode == "semantic"
                    and (implementation is None or implementation in PRE_42)
                    and (enabled(settings.qwen) or settings.qwen.semantic_version in {"4.2", "4.3"})
                    else {}
                ),
                **(
                    {"semantic_version": settings.qwen.semantic_version}
                    if settings.nlp_extraction_mode == "semantic"
                    and settings.qwen.semantic_version != "3.3.8"
                    and (implementation is None or implementation in PRE_42)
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
