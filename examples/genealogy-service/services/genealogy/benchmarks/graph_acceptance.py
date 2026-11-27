"""C-04.6 connected synthetic measurement; not a production SLA or accuracy sample."""

import ctypes
import importlib
import json
import os
import platform
import sys
from functools import partial
from pathlib import Path

from genealogy_matching.graph import (
    GraphInput,
    GraphTraversal,
    TraversalLimits,
    TraversalState,
    build_graph,
)

SERVICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE / "tests"))
synthetic = importlib.import_module("test_graph_scale").synthetic
measure = importlib.import_module("graph_scale").measure


def hardware():
    memory = None
    if sys.platform == "win32":

        class Memory(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                *[
                    (n, ctypes.c_ulonglong)
                    for n in (
                        "physical",
                        "available",
                        "page",
                        "free_page",
                        "virtual",
                        "free_virtual",
                        "extended",
                    )
                ],
            ]

        status = Memory()
        status.length = ctypes.sizeof(Memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            memory = status.physical
    elif hasattr(os, "sysconf"):
        memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return {
        "os": platform.platform(),
        "cpu": platform.processor(),
        "logical_cpus": os.cpu_count(),
        "physical_memory_bytes": memory,
        "python": sys.version,
        "architecture": platform.machine(),
    }


def scenario(shape):
    data, prep = measure(partial(synthetic, shape=shape))
    if shape == "chain":
        extra = data.relations[0].model_copy(
            update={
                "relation_id": "cycle",
                "revision_id": "cycle-v1",
                "subject_id": "s-m999",
                "object_id": "s-m0",
            }
        )
        data = GraphInput(**{**data.model_dump(), "relations": (*data.relations, extra)})
    original = data.model_dump_json()
    graph, build = measure(partial(build_graph, data))
    index, indexing = measure(partial(GraphTraversal, graph))
    limits = TraversalLimits(time_budget_seconds=60)
    center = "person:s-person0"
    full, walk = measure(partial(index.walk, center, limits=limits))

    def paged():
        state = None
        nodes = []
        edges = []
        pages = 0
        reasons = set()
        while True:
            part = index.walk(
                center,
                limits=TraversalLimits(max_nodes=25, max_edges=40, time_budget_seconds=60),
                continuation=state,
            )
            nodes.extend(n.key for n in part.nodes)
            edges.extend(e.key for e in part.edges)
            pages += 1
            reasons.update(part.reasons)
            assert pages < 5000
            if not part.continuation:
                break
            assert part.truncated
            state = TraversalState.model_validate_json(part.continuation.model_dump_json())
        assert len(nodes) == len(set(nodes)) == 1000
        assert len(edges) == len(set(edges)) == len(graph.edges)
        assert set(nodes) == {n.key for n in full.nodes}
        assert set(edges) == {e.key for e in full.edges}
        return {
            "pages": pages,
            "truncation_reasons": sorted(reasons),
            "nodes": len(nodes),
            "edges": len(edges),
        }

    pages, paging = measure(paged)
    rebuilt, repeat = measure(partial(build_graph, data))
    assert graph == rebuilt and len(full.nodes) == 1000 and not full.truncated
    assert len(full.edges) == len(graph.edges) and data.model_dump_json() == original
    return {
        "shape": shape,
        "connected": True,
        "cycle_present": True,
        "unique_nodes": len(graph.nodes),
        "unique_edges": len(graph.edges),
        "snapshot_id": graph.snapshot_id,
        "deterministic_rebuild": True,
        "no_input_mutation": True,
        "prepare": prep,
        "build": build,
        "index": indexing,
        "full_walk": walk,
        "all_pages": paging,
        "repeat_build": repeat,
        "paging": pages,
        "graph_config": graph.config.model_dump(mode="json"),
        "full_limits": limits.model_dump(mode="json"),
        "algorithm_version": graph.algorithm_version,
    }


def main(destination=None):
    result = {
        "kind": "synthetic technical measurement, not customer acceptance or production SLA",
        "hardware": hardware(),
        "memory_measurement": "tracemalloc peak additional Python allocation per stage; not process RSS",
        "scenarios": [scenario(shape) for shape in ("chain", "complex")],
    }
    path = Path(destination or SERVICE / "benchmarks/c046-graph.json").resolve()
    if not path.is_relative_to(SERVICE):
        raise ValueError("Output must stay in service")
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
