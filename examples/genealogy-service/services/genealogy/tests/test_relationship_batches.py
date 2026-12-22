"""Synthetic namesakes with deliberately distant occurrence IDs and exact evidence."""

import hashlib
import time

import pytest
from genealogy_matching.models import (
    EvidenceSpan,
    MatchingDataset,
    Mention,
    SourceRef,
    TextVersion,
    UncertainValue,
)
from genealogy_matching.relationships import InferenceConfig, build_context, infer_relationships
from genealogy_matching.relationships.batches import publication_batches
from genealogy_matching.relationships.inference_models import InferenceResult


def source(count):
    child = "Петров Иван Петрович"
    parent = "Петров Петр Иванович"
    text = ""
    mentions, spans, expected = [], [], set()

    def mention(mid, name, at):
        mentions.append(
            Mention(
                id=mid,
                name=UncertainValue(value=name, original=name, precision="exact"),
                original_text=name,
                input_version_ids=("v",),
                source_refs=(
                    SourceRef(source_id="source", document_id="doc", page_id="page", quote=name),
                ),
            )
        )
        spans.append(
            EvidenceSpan(entity_id=mid, input_version_id="v", start=at, end=at + len(name))
        )

    for i in range(count // 2):
        cid = f"child-{i:05}"
        pid = f"parent-{i:05}"
        mention(cid, child, len(text))
        mention(pid, parent, len(text) + len(child) + len(" — сын "))
        text += f"{child} — сын {parent}.\n"
        expected.add((pid, cid))
    if count % 2:
        mention("unrelated", child, len(text))
        text += child + "."
    version = TextVersion(
        id="v",
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_id="source",
        document_id="doc",
        page_id="page",
    )
    return build_context(
        MatchingDataset(inputs=(version,), mentions=tuple(mentions), spans=tuple(spans))
    ), expected


@pytest.mark.parametrize("count", [50, 100, 101, 106, 150, 500, 1000])
def test_global_evidence_and_bounded_publication(count):
    context, gold = source(count)
    config = InferenceConfig(
        max_participants=1000,
        max_hypotheses=5000,
        max_evidence=15000,
        max_context_bytes=20_000_000,
        time_budget_seconds=30,
    )
    started = time.perf_counter()
    cpu = time.process_time()
    result = infer_relationships(context, config)
    assert not result.truncated, result.truncation_reasons
    batches = publication_batches(result)
    actual = {(p.subject.mention_id, p.object.mention_id) for g in batches for p in g.proposals}
    assert actual == gold
    assert sum(len(g.proposals) for g in batches) == len(gold)
    assert {e.id for g in batches for e in g.evidence} == {e.id for e in result.evidence}
    for group in batches:
        InferenceResult.model_validate(group.model_dump())
        assert (
            len({m for p in group.proposals for m in (p.subject.mention_id, p.object.mention_id)})
            <= 100
        )
        assert all(
            r.quote in context.dataset.inputs[0].text
            for p in group.proposals
            for r in p.source_refs
        )
    print(
        f"RELATION_SCALE participants={count} groups={len(batches)} pairs={len(actual)} seconds={time.perf_counter() - started:.3f} cpu={time.process_time() - cpu:.3f}"
    )


@pytest.mark.parametrize("count", [5000, 10000])
def test_global_participant_limit_stops_inference(count):
    context, _ = source(count)
    result = infer_relationships(context, InferenceConfig(max_participants=1000))
    assert result.truncated and "max_participants" in result.truncation_reasons
    assert not result.proposals
