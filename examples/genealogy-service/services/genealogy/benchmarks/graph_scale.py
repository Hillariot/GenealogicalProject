"""Synthetic C-04 benchmark; no network/DB. Run from this service directory.

Input factories are shared with the regression tests; pytest is a development dependency.
"""

import gc
import importlib
import json
import sys
import time
import tracemalloc
from functools import partial
from pathlib import Path

from genealogy_matching.graph import (
    GraphInput,
    GraphTraversal,
    IdentityDecision,
    TraversalLimits,
    build_graph,
    dataset_fingerprint,
    plan_update,
    reassess,
)
from genealogy_matching.models import MatchingDataset
from genealogy_matching.relationships import RelationshipSpec

SERVICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE / "tests"))
_factories = importlib.import_module("test_graph_scale")
combine, contexts, corrected, synthetic = (
    _factories.combine,
    _factories.contexts,
    _factories.corrected,
    _factories.synthetic,
)


def measure(action):
    gc.collect()
    tracemalloc.start()
    started = time.perf_counter()
    value = action()
    seconds = time.perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return value, {"seconds": round(seconds, 6), "peak_allocated_bytes": peak}


def large_family():
    parts = [synthetic(10, prefix=f"d{i}") for i in range(100)]
    data = combine(*parts)
    bridges = []
    for i in range(99):
        bridges.append(
            parts[i]
            .relations[0]
            .model_copy(
                update={
                    "relation_id": f"bridge{i}",
                    "subject_id": f"d{i}-m9",
                    "object_id": f"d{i + 1}-m0",
                    "relationship": RelationshipSpec(kind="spouse"),
                }
            )
        )
    datasets = list(data.datasets)
    for i in (0, 1):
        datasets[i] = MatchingDataset.model_validate(
            {
                **datasets[i].model_dump(),
                "identities": tuple(
                    group for group in datasets[i].identities if f"d{i}-m0" not in group.mention_ids
                ),
            }
        )
    return GraphInput(
        **{
            **data.model_dump(),
            "datasets": tuple(datasets),
            "relations": (*data.relations, *bridges),
        }
    )


def main(destination):
    results = {
        "kind": "synthetic; not production performance",
        "memory": "additional Python allocations per stage, tracemalloc enabled",
        "scenarios": {},
    }
    for shape in ("chain", "branch", "complex"):
        data, prep = measure(partial(synthetic, shape=shape))
        graph, build = measure(partial(build_graph, data))
        index, index_metrics = measure(partial(GraphTraversal, graph))
        full, walk = measure(
            partial(index.walk, "person:s-person0", limits=TraversalLimits(time_budget_seconds=60))
        )
        bounded, small = measure(
            partial(
                index.walk, "person:s-person0", limits=TraversalLimits(max_nodes=25, max_edges=40)
            )
        )
        assert (
            len(full.nodes) == 1000 and len(full.edges) == len(graph.edges) and not full.truncated
        )
        results["scenarios"][shape] = {
            "prepare": prep,
            "build": build,
            "index": index_metrics,
            "full_walk": walk,
            "bounded_walk": small,
            "nodes": len(full.nodes),
            "edges": len(full.edges),
            "bounded_nodes": len(bounded.nodes),
            "bounded_reasons": bounded.reasons,
        }
    data, prep = measure(large_family)
    graph, build = measure(partial(build_graph, data))
    assert len(GraphTraversal(graph).walk("mention:d0-m0").nodes) == 1000
    for name in ("one_fact", "family_branch", "confirmed_matching"):

        def prepare(name=name):
            if name == "one_fact":
                return corrected(data, "age")
            if name == "family_branch":
                return corrected(corrected(data, "name"), "place")
            decision = IdentityDecision(
                proposal_id="benchmark-match",
                revision_id="mv",
                decision_id="md",
                left="d0-m0",
                right="d1-m0",
                status="confirmed",
                current=True,
                input_fingerprints=(
                    dataset_fingerprint(data.datasets[0]),
                    dataset_fingerprint(data.datasets[1]),
                ),
            )
            return GraphInput(**{**data.model_dump(), "identities": (decision,)})

        latest, change_prep = measure(prepare)
        plan, planning = measure(partial(plan_update, graph, latest))
        ctx, ctx_prep = measure(partial(contexts, latest, plan))
        update, timing = measure(partial(reassess, graph, latest, ctx, plan=plan))
        assert update.applied
        results["scenarios"][name] = {
            "prepare": change_prep,
            "context_prepare": ctx_prep,
            "planning": planning,
            "reassessment_including_projection": timing,
            "scope_documents": len(plan.document_ids),
            "inference_calls": len(update.inference_results),
            "nodes": len(update.snapshot.nodes),
        }
    results["large_family_prepare"] = prep
    results["large_family_build"] = build
    path = Path(destination).resolve()
    if not path.is_relative_to(SERVICE):
        raise ValueError("Benchmark output must be inside the service")
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else SERVICE / "benchmarks/c044-graph.json")
