"""Indexed iterative BFS. Continuations are snapshot-bound deltas, not full graphs."""

from collections import defaultdict, deque
from time import monotonic
from typing import Literal

from pydantic import Field

from ..models import Digest, Model
from ..relationships.models import digest
from .models import GraphEdge, GraphNode, GraphSnapshot


class TraversalOptions(Model):
    mode: Literal["component", "ancestors", "descendants", "spouses", "neighbors"] = "component"
    through_spouses: bool = False
    include_stale: bool = False
    include_weak: bool = False
    audit: bool = False
    max_depth: int = Field(default=1000, ge=0)


class TraversalLimits(Model):
    max_nodes: int = Field(default=1000, ge=1)
    max_edges: int = Field(default=10000, ge=1)
    max_steps: int = Field(default=100000, ge=1)
    max_neighbors: int = Field(default=10000, ge=1)
    time_budget_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)


class TraversalState(Model):
    snapshot_id: Digest
    options_sha256: Digest
    center: str
    queue: tuple[tuple[str, int, int], ...]
    seen_nodes: tuple[str, ...]
    seen_edges: tuple[str, ...]
    emitted_nodes: tuple[str, ...]
    depth_omitted: tuple[str, ...] = ()


class TraversalResult(Model):
    snapshot_id: Digest
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    truncated: bool
    reasons: tuple[str, ...]
    processed_nodes: int
    examined_edges: int
    total_nodes: int
    total_edges: int
    continuation: TraversalState | None = None
    warnings: tuple[str, ...] = ()


class GraphTraversal:
    """Construct once in O(V+E), then reuse adjacency across bounded page calls.

    Edge deltas may reference nodes emitted on earlier pages. State belongs to a
    trusted caller; authenticate externally before accepting it from a client.
    """

    def __init__(self, snapshot: GraphSnapshot, options: TraversalOptions | None = None):
        self.snapshot = snapshot
        self.options = options or TraversalOptions()
        self.options_sha256 = digest(self.options.model_dump(mode="json"))
        self.nodes = {n.key: n for n in snapshot.nodes}
        self.edges = {
            e.key: e
            for e in snapshot.projection(
                audit=self.options.audit,
                include_stale=self.options.include_stale,
                include_weak=self.options.include_weak,
            )
        }
        adjacency = defaultdict(list)
        for e in self.edges.values():
            for node, other in ((e.source, e.target), (e.target, e.source)):
                forward = node == e.source
                mode = self.options.mode
                directed = e.relationship.kind in {"parent", "adoptive_parent"}
                allowed = mode in {"component", "neighbors"} or (
                    directed
                    and (
                        (mode == "descendants" and forward) or (mode == "ancestors" and not forward)
                    )
                )
                if e.relationship.kind == "spouse" and (
                    mode == "spouses" or self.options.through_spouses
                ):
                    allowed = True
                if allowed:
                    adjacency[node].append((other, e.key))
        self.adjacency = {k: tuple(sorted(set(v))) for k, v in adjacency.items()}

    def walk(
        self,
        center: str,
        *,
        limits: TraversalLimits | None = None,
        continuation: TraversalState | None = None,
        clock=monotonic,
    ) -> TraversalResult:
        limits = limits or TraversalLimits()
        if center not in self.nodes:
            raise KeyError(center)
        if continuation:
            state = TraversalState.model_validate(continuation.model_dump())
            if (state.snapshot_id, state.options_sha256, state.center) != (
                self.snapshot.snapshot_id,
                self.options_sha256,
                center,
            ):
                raise ValueError("Stale or incompatible traversal continuation")
            if (
                not set(state.seen_nodes) <= self.nodes.keys()
                or not set(state.seen_edges) <= self.edges.keys()
            ):
                raise ValueError("Unknown continuation references")
            if not set(state.emitted_nodes) <= set(state.seen_nodes):
                raise ValueError("Invalid emitted nodes")
            if any(
                n not in state.seen_nodes
                or d < 0
                or pos < 0
                or pos > len(self.adjacency.get(n, ()))
                for n, d, pos in state.queue
            ):
                raise ValueError("Invalid traversal cursor")
            queue = deque(state.queue)
            seen = set(state.seen_nodes)
            emitted = set(state.emitted_nodes)
            seen_edges = set(state.seen_edges)
            omitted = set(state.depth_omitted)
        else:
            queue = deque([(center, 0, 0)])
            seen = {center}
            emitted = set()
            seen_edges = set()
            omitted = set()
        output_nodes = []
        output_edges = []
        reasons = []
        processed = examined = steps = neighbors = 0
        started = clock()
        depth_limit = (
            min(self.options.max_depth, 1)
            if self.options.mode == "neighbors"
            else self.options.max_depth
        )
        while queue:
            if steps >= limits.max_steps:
                reasons.append("max_steps")
                break
            if clock() - started >= limits.time_budget_seconds:
                reasons.append("time_budget_seconds")
                break
            steps += 1
            node, depth, pos = queue[0]
            if node not in emitted:
                if len(output_nodes) >= limits.max_nodes:
                    reasons.append("max_nodes")
                    break
                output_nodes.append(self.nodes[node])
                emitted.add(node)
            if self.options.mode == "neighbors" and depth > 0:
                queue.popleft()
                processed += 1
                continue
            adjacent = self.adjacency.get(node, ())
            if pos == len(adjacent):
                queue.popleft()
                processed += 1
                continue
            if neighbors >= limits.max_neighbors:
                reasons.append("max_neighbors")
                break
            other, eid = adjacent[pos]
            if depth >= depth_limit and other not in seen:
                omitted.add(eid)
                queue[0] = (node, depth, pos + 1)
                examined += 1
                neighbors += 1
                continue
            if eid not in seen_edges and len(output_edges) >= limits.max_edges:
                reasons.append("max_edges")
                break
            # Do not consume a new endpoint until it fits; resume at the same edge.
            if other not in emitted and len(output_nodes) >= limits.max_nodes:
                reasons.append("max_nodes")
                break
            queue[0] = (node, depth, pos + 1)
            examined += 1
            neighbors += 1
            if other not in seen:
                seen.add(other)
                queue.append((other, depth + 1, 0))
            if other not in emitted:
                output_nodes.append(self.nodes[other])
                emitted.add(other)
            if eid not in seen_edges:
                output_edges.append(self.edges[eid])
                seen_edges.add(eid)
        omitted -= seen_edges
        if not queue and omitted:
            reasons.append("max_depth")
        state = (
            TraversalState(
                snapshot_id=self.snapshot.snapshot_id,
                options_sha256=self.options_sha256,
                center=center,
                queue=tuple(queue),
                seen_nodes=tuple(sorted(seen)),
                seen_edges=tuple(sorted(seen_edges)),
                emitted_nodes=tuple(sorted(emitted)),
                depth_omitted=tuple(sorted(omitted)),
            )
            if queue
            else None
        )
        truncated = bool(reasons)
        return TraversalResult(
            snapshot_id=self.snapshot.snapshot_id,
            nodes=tuple(output_nodes),
            edges=tuple(output_edges),
            truncated=truncated,
            reasons=tuple(reasons),
            processed_nodes=processed,
            examined_edges=examined,
            total_nodes=len(emitted),
            total_edges=len(seen_edges),
            continuation=state,
            warnings=("Incomplete graph; not a complete connected component.",)
            if truncated
            else (),
        )
