"""Final C-04 acceptance suite adds cross-feature checks; existing suites remain enabled."""

import socket

import pytest
from genealogy_matching.graph import (
    GraphInput,
    GraphSnapshot,
    GraphTraversal,
    TraversalLimits,
    TraversalState,
    build_graph,
    plan_update,
    reassess,
    verify_graph_provenance,
)
from test_graph_scale import contexts, corrected, synthetic


@pytest.mark.parametrize("shape", ["chain", "complex"])
def test_1000_people_complete_paged_and_reproducible_without_network(shape, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Graph must work offline")

    monkeypatch.setattr(socket, "socket", forbidden)
    data = synthetic(shape=shape)
    before = data.model_dump_json()
    graph = build_graph(data)
    assert build_graph(data) == graph
    restored = GraphSnapshot.model_validate_json(graph.model_dump_json())
    assert restored == graph
    index = GraphTraversal(restored)
    center = graph.nodes[0].key
    full = index.walk(center)
    assert not full.truncated and len(full.nodes) == 1000
    state = None
    nodes = []
    edges = []
    pages = 0
    while True:
        part = index.walk(
            center, limits=TraversalLimits(max_nodes=23, max_edges=31), continuation=state
        )
        nodes.extend(n.key for n in part.nodes)
        edges.extend(e.key for e in part.edges)
        pages += 1
        assert pages < 3000
        if not part.continuation:
            break
        assert part.truncated
        state = TraversalState.model_validate_json(part.continuation.model_dump_json())
    assert pages > 1 and len(nodes) == len(set(nodes)) == 1000
    assert len(edges) == len(set(edges)) == len(full.edges) == len(graph.edges)
    assert data.model_dump_json() == before


def test_empty_and_single_person_without_invented_parents():
    empty = build_graph(GraphInput(datasets=(), source_revision="empty"))
    assert not empty.nodes and not empty.edges
    one = build_graph(synthetic(1))
    assert len(one.nodes) == 1 and not one.edges


@pytest.mark.parametrize("change", ["birth_date", "place", "age", "ocr", "extraction"])
def test_final_reanalysis_history_sources_and_neighbor_branch(change):
    from test_graph_scale import combine

    data = combine(synthetic(5, prefix="left"), synthetic(5, prefix="right"))
    old = build_graph(data)
    old_bytes = old.model_dump_json()
    latest = corrected(data, change)
    plan = plan_update(old, latest)
    result = reassess(old, latest, contexts(latest, plan), plan=plan)
    assert result.applied and result.previous == old
    assert old.model_dump_json() == old_bytes
    assert "right-doc" not in plan.document_ids
    assert [n for n in old.nodes if "right" in n.key] == [
        n for n in result.snapshot.nodes if "right" in n.key
    ]
    assert verify_graph_provenance(old).valid
