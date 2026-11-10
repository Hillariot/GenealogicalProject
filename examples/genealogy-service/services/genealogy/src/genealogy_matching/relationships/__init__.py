"""C-02 public offline relationship interface; inference never confirms a relationship."""

from .context import (
    RelationshipContext,
    build_context,
    context_from_artifact,
    context_from_extraction,
)
from .engine import extract_direct_evidence, refresh_current, verify_provenance
from .family import validate_family
from .inference import infer_relationships, verify_inference_provenance
from .inference_models import (
    INFERENCE_VERSION,
    ConfirmedKinship,
    ExplanationFactor,
    FamilyConflict,
    InferenceConfig,
    InferenceResult,
    ScoredRelationship,
)
from .models import (
    ALGORITHM_VERSION,
    Participant,
    ProvenanceRef,
    RelationshipEvidence,
    RelationshipKind,
    RelationshipProposal,
    RelationshipResult,
    RelationshipSpec,
    RelationshipView,
    ReviewStatus,
)

__all__ = [
    "ALGORITHM_VERSION",
    "Participant",
    "ProvenanceRef",
    "RelationshipContext",
    "RelationshipEvidence",
    "RelationshipKind",
    "RelationshipProposal",
    "RelationshipResult",
    "RelationshipSpec",
    "RelationshipView",
    "ReviewStatus",
    "build_context",
    "context_from_artifact",
    "context_from_extraction",
    "extract_direct_evidence",
    "refresh_current",
    "verify_provenance",
]

__all__ += [
    "INFERENCE_VERSION",
    "ConfirmedKinship",
    "ExplanationFactor",
    "FamilyConflict",
    "InferenceConfig",
    "InferenceResult",
    "ScoredRelationship",
    "infer_relationships",
    "validate_family",
    "verify_inference_provenance",
]
