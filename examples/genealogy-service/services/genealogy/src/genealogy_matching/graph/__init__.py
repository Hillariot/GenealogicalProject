"""Offline C-04 graph API. Optional source adapters never connect to a backend."""

from .builder import build_graph, dataset_fingerprint, validate_graph
from .models import (
    GraphConfig,
    GraphDataProvider,
    GraphEdge,
    GraphInput,
    GraphNode,
    GraphRelation,
    GraphSnapshot,
    IdentityDecision,
)

__all__ = [
    "build_graph",
    "dataset_fingerprint",
    "validate_graph",
    "GraphConfig",
    "GraphDataProvider",
    "GraphEdge",
    "GraphInput",
    "GraphNode",
    "GraphRelation",
    "GraphSnapshot",
    "IdentityDecision",
]

from .traversal import (
    GraphTraversal,
    TraversalLimits,
    TraversalOptions,
    TraversalResult,
    TraversalState,
)
from .updates import (
    DependencyPlan,
    GraphDifference,
    GraphUpdate,
    UpdateLimits,
    compare_graphs,
    dependency_index,
    plan_update,
    reassess,
)

__all__ += [
    "GraphTraversal",
    "TraversalOptions",
    "TraversalLimits",
    "TraversalState",
    "TraversalResult",
    "DependencyPlan",
    "GraphUpdate",
    "GraphDifference",
    "UpdateLimits",
    "plan_update",
    "reassess",
    "compare_graphs",
    "dependency_index",
]
