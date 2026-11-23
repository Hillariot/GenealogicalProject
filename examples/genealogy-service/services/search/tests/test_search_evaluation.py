"""Hand-calculated retrieval metrics, independent of the production search algorithm."""

import pytest
from genealogy_search.evaluation import evaluate_run


def run_data():
    return dict(
        synthetic=True,
        labels_exhaustive=True,
        judgment_scope="Three fully labelled synthetic occurrences",
        index_bytes=123,
        queries=[
            dict(
                query_id="q",
                relevant_ids=["a", "b"],
                search_ms=12.5,
                results=[
                    dict(hit_id="x", kind="ocr_text"),
                    dict(hit_id="a", kind="extracted_mention"),
                    dict(hit_id="a", kind="extracted_mention"),
                    dict(hit_id="b", kind="ocr_text"),
                ],
            )
        ],
    )


def test_known_ranking_duplicate_accounting_and_cutoff():
    result = evaluate_run(run_data(), k=2)
    row = result["queries"][0]
    assert (row["recall_at_k"], row["precision_at_k"], result["mrr"]) == (0.5, 0.5, 0.5)
    assert (row["result_count"], row["unique_result_count"], row["duplicate_count"]) == (4, 3, 1)
    assert (row["ocr_only_count"], row["false_positive_count"]) == (2, 1)
    assert result["index_bytes"] == 123 and result["mean_search_ms"] == 12.5


def test_short_list_uses_k_and_empty_truth_has_no_recall():
    data = run_data()
    data["queries"][0]["results"] = [dict(hit_id="a", kind="ocr_text")]
    data["queries"].append(dict(query_id="empty", relevant_ids=[], results=[]))
    result = evaluate_run(data, k=4)
    assert result["macro_precision_at_k"] == 0.125
    assert result["macro_recall_at_k"] == 0.5 and result["mrr"] == 1
    assert result["queries"][1]["recall_at_k"] is None


def test_no_relevant_hit_has_zero_reciprocal_rank():
    data = run_data()
    data["queries"][0]["results"] = []
    result = evaluate_run(data)
    assert result["mrr"] == result["macro_recall_at_k"] == 0


@pytest.mark.parametrize("k", [0, -1, True, 1.5])
def test_invalid_cutoff(k):
    with pytest.raises(ValueError):
        evaluate_run(run_data(), k=k)


@pytest.mark.parametrize(
    "field,value", [("labels_exhaustive", False), ("synthetic", None), ("index_bytes", -1)]
)
def test_missing_scope_or_invalid_measurements(field, value):
    data = run_data()
    data[field] = value
    with pytest.raises(ValueError):
        evaluate_run(data)


@pytest.mark.parametrize("elapsed", [-1, float("nan"), float("inf"), True])
def test_nonphysical_latency_is_rejected(elapsed):
    data = run_data()
    data["queries"][0]["search_ms"] = elapsed
    with pytest.raises(ValueError):
        evaluate_run(data)
