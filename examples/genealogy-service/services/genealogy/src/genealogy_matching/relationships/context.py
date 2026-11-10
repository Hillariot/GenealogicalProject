"""Validate and snapshot existing C-01 datasets; B/API remain optional adapters."""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import model_validator

from ..adapters import from_artifact, from_extraction
from ..models import MatchingDataset, Model
from .models import digest


class RelationshipContext(Model):
    dataset: MatchingDataset
    text_structure: Literal["prose", "unknown"] = "prose"

    @model_validator(mode="after")
    def revalidate(self):
        # Revalidate even model_copy(update=...) and nested mutable source metadata.
        MatchingDataset.model_validate(self.dataset.model_dump())
        return self

    @property
    def sha256(self) -> str:
        data = self.model_dump(mode="json")
        # Collection order is not evidence. Preserve ordering within textual inputs.
        for key in ("inputs", "mentions", "facts", "hypotheses", "identities"):
            data["dataset"][key].sort(key=lambda item: item["id"])
        data["dataset"]["spans"].sort(
            key=lambda item: (item["input_version_id"], item["entity_id"])
        )
        return digest(data)


def build_context(
    dataset: MatchingDataset, *, text_structure: Literal["prose", "unknown"] = "prose"
) -> RelationshipContext:
    return RelationshipContext(
        dataset=MatchingDataset.model_validate(dataset.model_dump()),
        text_structure=text_structure,
    )


def context_from_extraction(
    result, *, extraction_version_id=None, status="available", text_structure="prose"
) -> RelationshipContext:
    return build_context(
        from_extraction(result, extraction_version_id=extraction_version_id, status=status),
        text_structure=text_structure,
    )


def context_from_artifact(
    artifact: Mapping[str, Any], *, status="available", text_structure="prose"
) -> RelationshipContext:
    """Use an API-verified DTO. Envelope bytes cannot be authenticated from a projection."""
    return build_context(from_artifact(artifact, status=status), text_structure=text_structure)
