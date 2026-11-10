"""Validate and snapshot existing C-01 datasets; B/API remain optional adapters."""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import model_validator

from ..adapters import from_artifact, from_extraction
from ..models import Identifier, MatchingDataset, Model
from .inference_models import ConfirmedKinship
from .models import digest


class RelationshipContext(Model):
    dataset: MatchingDataset
    confirmed_links: tuple[ConfirmedKinship, ...] = ()
    source_groups: tuple[tuple[Identifier, Identifier], ...] = ()
    text_structure: Literal["prose", "unknown"] = "prose"

    @model_validator(mode="after")
    def revalidate(self):
        # Revalidate even model_copy(update=...) and nested mutable source metadata.
        MatchingDataset.model_validate(self.dataset.model_dump())
        mids = {m.id for m in self.dataset.mentions}
        versions = {v.id: v for v in self.dataset.inputs}
        facts = {f.id for f in self.dataset.facts}
        if len({link.id for link in self.confirmed_links}) != len(self.confirmed_links):
            raise ValueError("Duplicate reviewed link IDs")
        for link in self.confirmed_links:
            if not {link.subject_id, link.object_id} <= mids:
                raise ValueError("Reviewed link refers to missing mentions")
            for ref in link.source_refs:
                v = versions.get(ref.input_version_id)
                if v is None or (ref.source_id, ref.document_id, ref.page_id, ref.text_sha256) != (
                    v.source_id,
                    v.document_id,
                    v.page_id,
                    v.sha256,
                ):
                    raise ValueError("Reviewed source differs from input")
                if not set(ref.mention_ids) <= mids or not set(ref.fact_ids) <= facts:
                    raise ValueError("Reviewed source has missing entity references")
                if not ref.quote or ref.quote not in v.text:
                    raise ValueError("Reviewed source requires a verifiable quote")
                snapshot = self.dataset.source_snapshot
                if snapshot and snapshot.get("id") != v.source_id:
                    snapshot = None
                if (
                    ref.extraction_version_id,
                    ref.artifact_sha256,
                    ref.source_snapshot_sha256,
                    ref.archive_description,
                    ref.source_url,
                ) != (
                    self.dataset.extraction_version_id,
                    self.dataset.artifact_sha256,
                    digest(snapshot) if snapshot else None,
                    snapshot.get("archive_description") if snapshot else None,
                    snapshot.get("url") if snapshot else None,
                ):
                    raise ValueError("Reviewed source metadata or version differs")
                if ref.start is not None and v.text[ref.start : ref.end] != ref.quote:
                    raise ValueError("Reviewed quote differs from coordinates")
        if len(dict(self.source_groups)) != len(self.source_groups):
            raise ValueError("Each source has one independent origin group")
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
        data["confirmed_links"].sort(key=lambda item: item["id"])
        data["source_groups"].sort()
        # Preserve fingerprints persisted by C-02.1/2 when no new inputs are supplied.
        for key in ("confirmed_links", "source_groups"):
            if not data[key]:
                data.pop(key)
        return digest(data)


def build_context(
    dataset: MatchingDataset,
    *,
    text_structure: Literal["prose", "unknown"] = "prose",
    confirmed_links: tuple[ConfirmedKinship, ...] = (),
    source_groups: tuple[tuple[Identifier, Identifier], ...] = (),
) -> RelationshipContext:
    return RelationshipContext(
        dataset=MatchingDataset.model_validate(dataset.model_dump()),
        text_structure=text_structure,
        confirmed_links=confirmed_links,
        source_groups=source_groups,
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
