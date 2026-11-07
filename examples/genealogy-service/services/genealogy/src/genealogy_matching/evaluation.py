"""Retrieval metrics only. The caller must establish independent ground truth before searching."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RetrievalCase:
    relevant_ids: frozenset[str]
    ranked_ids: tuple[str, ...]


def retrieval_metrics(cases: tuple[RetrievalCase, ...], k: int):
    if k < 1 or not cases or any(not c.relevant_ids for c in cases):
        raise ValueError("Positive K and nonempty, independently labelled cases required")
    if any(len(set(c.ranked_ids)) != len(c.ranked_ids) for c in cases):
        raise ValueError("Duplicate retrieved IDs distort metrics")
    precision, recall, reciprocal, false = [], [], [], 0
    for case in cases:
        top = case.ranked_ids[:k]
        hits = len(set(top) & case.relevant_ids)
        precision.append(hits / k)
        recall.append(hits / len(case.relevant_ids))
        reciprocal.append(
            next((1 / i for i, mid in enumerate(case.ranked_ids, 1) if mid in case.relevant_ids), 0)
        )
        false += len(set(top) - case.relevant_ids)
    n = len(cases)
    return {
        "k": k,
        "queries": n,
        "precision_at_k": sum(precision) / n,
        "recall_at_k": sum(recall) / n,
        "mrr": sum(reciprocal) / n,
        "false_suggestions_at_k": false,
        "retrieved_at_k": sum(min(k, len(c.ranked_ids)) for c in cases),
    }
