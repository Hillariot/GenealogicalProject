"""Synthetic measured sibling comparisons and bounded connected-family benchmark.

No historical accuracy or production SLA is inferred. Run beside relationship_inference.py.
"""

import json
import platform
import time
import tracemalloc
from datetime import UTC, datetime
from hashlib import sha256

import genealogy_matching.relationships.inference as implementation
from genealogy_matching.models import (
    MatchingDataset,
    Mention,
    ResearcherConfirmation,
    SourceRef,
    TextVersion,
    UncertainValue,
)
from genealogy_matching.relationships import (
    ConfirmedKinship,
    InferenceConfig,
    ProvenanceRef,
    RelationshipSpec,
    build_context,
    infer_relationships,
)
from relationship_inference import benchmark, family_context


def connected_context(people):
    sentences = [f"Parent record; Child {n}." for n in range(people - 1)]
    text = "\n".join(sentences)
    version = TextVersion(
        id="v",
        text=text,
        sha256=sha256(text.encode()).hexdigest(),
        source_id="s",
        document_id="d",
        page_id="p",
    )
    mentions = []
    for mid, name in [("parent", "Parent"), *[(f"c{n}", f"Child {n}") for n in range(people - 1)]]:
        mentions.append(
            Mention(
                id=mid,
                name=UncertainValue(value=name, precision="exact"),
                original_text=name,
                input_version_ids=("v",),
                source_refs=(SourceRef(source_id="s", document_id="d", page_id="p", quote=name),),
            )
        )
    links = []
    for n, sentence in enumerate(sentences):
        start = text.index(sentence)
        links.append(
            ConfirmedKinship(
                id=f"review{n}",
                subject_id="parent",
                object_id=f"c{n}",
                relationship=RelationshipSpec(kind="parent"),
                source_refs=(
                    ProvenanceRef(
                        source_id="s",
                        document_id="d",
                        page_id="p",
                        input_version_id="v",
                        text_sha256=version.sha256,
                        mention_ids=("parent", f"c{n}"),
                        quote=sentence,
                        start=start,
                        end=start + len(sentence),
                    ),
                ),
                confirmation=ResearcherConfirmation(
                    researcher_id="synthetic-reviewer",
                    confirmed_at=datetime(2020, 1, 1, tzinfo=UTC),
                    basis="Synthetic benchmark fixture only",
                ),
            )
        )
    return build_context(
        MatchingDataset(inputs=(version,), mentions=tuple(mentions)), confirmed_links=tuple(links)
    )


def measured(context, config):
    comparisons = 0
    original = implementation.combinations

    def counted(values, size):
        nonlocal comparisons
        for pair in original(values, size):
            comparisons += 1
            yield pair

    implementation.combinations = counted
    try:
        tracemalloc.start()
        started = time.perf_counter()
        result = infer_relationships(context, config)
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        implementation.combinations = original
    return {
        "participants": len(context.dataset.mentions),
        "measured_sibling_pair_iterations": comparisons,
        "proposals": len(result.proposals),
        "seconds_with_tracemalloc": round(elapsed, 6),
        "peak_python_mib": round(peak / 1024**2, 3),
        "truncated": result.truncated,
        "truncation_reasons": result.truncation_reasons,
    }


def main():
    config = InferenceConfig(max_context_bytes=20_000_000, time_budget_seconds=60)
    report = {
        "kind": "synthetic-technical-only",
        "python": platform.python_version(),
        "disjoint_families": [benchmark(n, 3) for n in (10, 50, 250)],
        "measured_1000_mentions": measured(family_context(250), config),
        "connected_1000_mentions_bounded": measured(
            connected_context(1000),
            config.model_copy(update={"max_hypotheses": 100, "max_evidence": 300}),
        ),
        "comparison_definition": "Actual yielded itertools.combinations pairs in sibling generation; excludes parser/factor operations",
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
