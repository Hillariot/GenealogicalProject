"""Hand-calculated retrieval metrics; not historical ground truth."""

import pytest
from genealogy_matching.evaluation import RetrievalCase, retrieval_metrics


def test_metrics_include_misses_and_false_suggestions():
    cases = (
        RetrievalCase(frozenset({"a", "b"}), ("wrong", "a", "b")),
        RetrievalCase(frozenset({"c"}), ("c",)),
        RetrievalCase(frozenset({"d"}), ()),
    )
    metrics = retrieval_metrics(cases, 2)
    assert metrics["precision_at_k"] == pytest.approx(1 / 3)
    assert metrics["recall_at_k"] == pytest.approx(0.5)
    assert metrics["mrr"] == pytest.approx(0.5)
    assert metrics["false_suggestions_at_k"] == 1


def test_labels_and_unique_ids_required():
    for cases, k in [
        ((), 1),
        ((RetrievalCase(frozenset(), ()),), 1),
        ((RetrievalCase(frozenset({"a"}), ("a", "a")),), 1),
        ((RetrievalCase(frozenset({"a"}), ()),), 0),
    ]:
        with pytest.raises(ValueError):
            retrieval_metrics(cases, k)
