"""Synthetic throughput benchmark; never an estimate of historical precision.

Run from the service directory: python benchmarks/relationship_inference.py
with the installed package or PYTHONPATH=src. No network, persistence or reviews.
"""

import argparse
import hashlib
import json
import platform
import statistics
import time
import tracemalloc
from datetime import UTC, datetime

from genealogy_matching.models import (
    Fact,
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


def family_context(families):
    versions, mentions, facts, links = [], [], [], []
    confirmation = ResearcherConfirmation(
        researcher_id="synthetic-reviewer",
        confirmed_at=datetime(2020, 1, 1, tzinfo=UTC),
        basis="Synthetic fixture, not an authenticated review",
    )
    for family in range(families):
        ids = [f"f{family}_{role}" for role in ("p", "q", "a", "b")]
        labels = [f"Person {mid}" for mid in ids]
        text = ". ".join(labels) + ". family assertions."
        vid, sid, doc, page = (f"{prefix}{family}" for prefix in ("v", "source", "doc", "page"))
        sha = hashlib.sha256(text.encode()).hexdigest()
        versions.append(
            TextVersion(id=vid, text=text, sha256=sha, source_id=sid, document_id=doc, page_id=page)
        )
        ref = SourceRef(source_id=sid, document_id=doc, page_id=page, quote=text)
        for mid, label in zip(ids, labels, strict=True):
            mentions.append(
                Mention(
                    id=mid,
                    name=UncertainValue(value=label, original=label, precision="exact"),
                    original_text=label,
                    source_refs=(ref,),
                    input_version_ids=(vid,),
                )
            )
        for parent in ids[:2]:
            for child in ids[2:]:
                fid = f"fact_{parent}_{child}"
                facts.append(
                    Fact(
                        id=fid,
                        subject_id=child,
                        predicate="biological_parent",
                        value=UncertainValue(value=parent, precision="exact"),
                        related_mention_id=parent,
                        source_refs=(ref,),
                        depends_on_ids=(child, vid),
                        basis="Synthetic family assertion",
                    )
                )
                links.append(
                    ConfirmedKinship(
                        id="review_" + fid,
                        subject_id=parent,
                        object_id=child,
                        relationship=RelationshipSpec(kind="parent", parentage="biological"),
                        source_refs=(
                            ProvenanceRef(
                                source_id=sid,
                                document_id=doc,
                                page_id=page,
                                input_version_id=vid,
                                text_sha256=sha,
                                mention_ids=(parent, child),
                                fact_ids=(fid,),
                                quote=text,
                                start=0,
                                end=len(text),
                            ),
                        ),
                        confirmation=confirmation,
                    )
                )
    return build_context(
        MatchingDataset(inputs=tuple(versions), mentions=tuple(mentions), facts=tuple(facts)),
        confirmed_links=tuple(links),
    )


def benchmark(families, repeats):
    started = time.perf_counter()
    context = family_context(families)
    preparation = time.perf_counter() - started
    config = InferenceConfig(
        max_participants=max(1000, families * 4),
        max_hypotheses=max(5000, families * 5),
        max_context_bytes=20_000_000,
        time_budget_seconds=60,
    )
    durations = []
    for _ in range(repeats):
        started = time.perf_counter()
        result = infer_relationships(context, config)
        durations.append(time.perf_counter() - started)
    tracemalloc.start()
    infer_relationships(context, config)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert not result.truncated
    assert len(result.proposals) == families * 5
    assert sum(p.relationship.kind == "sibling" for p in result.proposals) == families
    return dict(
        families=families,
        participants=families * 4,
        input_facts=families * 4,
        reviewed_links=families * 4,
        proposals=len(result.proposals),
        sibling_proposals=families,
        evidence=len(result.evidence),
        truncated=result.truncated,
        preparation_seconds=round(preparation, 6),
        inference_median_seconds=round(statistics.median(durations), 6),
        inference_range_seconds=[round(min(durations), 6), round(max(durations), 6)],
        peak_python_mib=round(peak / 1024**2, 3),
        repeats=repeats,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--families", nargs="+", type=int, default=[10, 50, 100])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1 or any(n < 1 for n in args.families):
        parser.error("Sizes and repeats must be positive")
    print(
        json.dumps(
            dict(
                kind="synthetic-throughput-only",
                python=platform.python_version(),
                platform=platform.platform(),
                results=[benchmark(n, args.repeats) for n in args.families],
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
