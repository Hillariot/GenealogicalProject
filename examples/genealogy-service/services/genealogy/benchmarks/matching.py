"""Offline synthetic benchmark: python benchmarks/matching.py --sizes 100 1000 5000."""

import argparse
import hashlib
import json
import statistics
import time
import tracemalloc

from genealogy_matching import (
    CollectionCandidateSource,
    MatchingDataset,
    MatchingEngine,
    Mention,
    NameParts,
    SearchConfig,
    SourceRef,
    TextVersion,
    UncertainValue,
    prepare_record,
)


def make_record(i, mid=None):
    # Stable pseudo-random Cyrillic surnames avoid sequential numeric name artifacts.
    digest = hashlib.sha256(str(i).encode()).digest()
    surname = "".join("абвгдежзиклмнопрстуфхцчш"[x % 23] for x in digest[:12]) + "ов"
    text = surname + " Иван Петрович"
    mid = mid or f"m-{i:07}"
    ref = SourceRef(source_id="s-" + mid, document_id="d-" + mid, page_id="p-" + mid, quote=text)
    v = TextVersion(
        id="v-" + mid,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        text=text,
        source_id=ref.source_id,
        document_id=ref.document_id,
        page_id=ref.page_id,
    )
    m = Mention(
        id=mid,
        name=UncertainValue(value=text, original=text, precision="exact"),
        original_text=text,
        source_refs=(ref,),
        input_version_ids=(v.id,),
        parts=NameParts(surname=surname, given_name="Иван", patronymic="Петрович"),
    )
    return prepare_record(MatchingDataset(inputs=(v,), mentions=(m,)), mid)


def run(size, repeats):
    tracemalloc.start()
    start = time.perf_counter()
    records = [make_record(i) for i in range(size)]
    source = CollectionCandidateSource(records)
    build = time.perf_counter() - start
    engine = MatchingEngine(source)
    # New occurrence, same name. Expected exact spelling must be retrieved first.
    query = make_record(size // 2, mid="query")
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        result = engine.search(query, SearchConfig(max_candidates=30, max_results=5))
        samples.append(time.perf_counter() - start)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    expected = f"m-{size // 2:07}"
    assert result.candidates[0].candidate_id == expected
    return dict(
        records=size,
        repeats=repeats,
        build_seconds=round(build, 4),
        search_median_seconds=round(statistics.median(samples), 4),
        search_min_seconds=round(min(samples), 4),
        search_max_seconds=round(max(samples), 4),
        checked=result.checked_candidates,
        pool=result.pool_size,
        postings=result.postings_visited,
        peak_traced_mib=round(peak / 1024**2, 2),
        top1_correct=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 5000])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps([run(n, args.repeats) for n in args.sizes], indent=2))
