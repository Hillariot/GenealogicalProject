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
