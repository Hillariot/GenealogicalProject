"""Offline metrics for frozen, explicitly labelled retrieval runs; never trains search."""

import argparse
import json
import math
from pathlib import Path


def evaluate_run(run: dict, *, k: int = 10) -> dict:
    """Treat relevant_ids as exhaustive within the caller's declared judgment scope.

    Precision@K uses K even when fewer hits were returned. Repeated IDs retain
    their first rank and are reported separately. Empty truth has undefined recall
    and reciprocal rank and is excluded from their macro averages.
    """
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise ValueError("k must be a positive integer")
    if (
        not isinstance(run.get("synthetic"), bool)
        or not isinstance(run.get("judgment_scope"), str)
        or not run["judgment_scope"].strip()
    ):
        raise ValueError("Declare synthetic and judgment_scope explicitly")
    if run.get("labels_exhaustive") is not True:
        raise ValueError("Metrics require exhaustive relevant_ids for the declared scope")
    queries = run.get("queries")
    if not isinstance(queries, list) or not queries:
        raise ValueError("queries must be a nonempty list")
    rows, query_ids = [], set()
    for query in queries:
        qid = query["query_id"]
        if not isinstance(qid, str) or not qid or qid in query_ids:
            raise ValueError("query_id must be a unique nonempty string")
        query_ids.add(qid)
        relevant = query["relevant_ids"]
        hits = query["results"]
        if not isinstance(relevant, list) or any(not isinstance(x, str) or not x for x in relevant):
            raise ValueError("relevant_ids must be a list of nonempty IDs")
        if len(set(relevant)) != len(relevant) or not isinstance(hits, list):
            raise ValueError("Duplicate relevance labels or invalid results")
        truth = set(relevant)
        ordered, seen = [], set()
        for hit in hits:
            identifier = hit["hit_id"]
            if not isinstance(identifier, str) or not identifier:
                raise ValueError("hit_id must be a nonempty string")
            if hit["kind"] not in {"ocr_text", "extracted_mention"}:
                raise ValueError("Unknown evidence kind")
            if identifier not in seen:
                ordered.append(hit)
                seen.add(identifier)
        top = ordered[:k]
        correct = sum(h["hit_id"] in truth for h in top)
        first = next((rank for rank, h in enumerate(ordered, 1) if h["hit_id"] in truth), None)
        elapsed = query.get("search_ms")
        if elapsed is not None and (
            isinstance(elapsed, bool)
            or not isinstance(elapsed, (float, int))
            or not math.isfinite(elapsed)
            or elapsed < 0
        ):
            raise ValueError("search_ms must be finite and nonnegative")
        rows.append(
            dict(
                query_id=qid,
                k=k,
                recall_at_k=correct / len(truth) if truth else None,
                precision_at_k=correct / k,
                reciprocal_rank=(1 / first if first else 0) if truth else None,
                result_count=len(hits),
                unique_result_count=len(ordered),
                duplicate_count=len(hits) - len(ordered),
                ocr_only_count=sum(h["kind"] == "ocr_text" for h in ordered),
                false_positive_count=sum(h["hit_id"] not in truth for h in ordered),
                returned_at_k=len(top),
                search_ms=elapsed,
            )
        )

    def mean(key):
        values = [r[key] for r in rows if r[key] is not None]
        return sum(values) / len(values) if values else None

    size = run.get("index_bytes")
    if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
        raise ValueError("index_bytes must be a nonnegative integer")
    return dict(
        schema_version="c-03.8-evaluation-1",
        synthetic=run["synthetic"],
        judgment_scope=run["judgment_scope"],
        warning="Declared labels are treated as exhaustive; small/synthetic results are not independent historical acceptance, identity accuracy or a production SLA.",
        k=k,
        macro_recall_at_k=mean("recall_at_k"),
        macro_precision_at_k=mean("precision_at_k"),
        mrr=mean("reciprocal_rank"),
        mean_search_ms=mean("search_ms"),
        index_bytes=size,
        queries=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--k", type=int, default=10)
    args = parser.parse_args()
    try:
        result = evaluate_run(json.loads(args.input.read_text(encoding="utf-8")), k=args.k)
    except (KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
