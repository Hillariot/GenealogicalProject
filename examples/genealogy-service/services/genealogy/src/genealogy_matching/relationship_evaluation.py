"""Offline evaluation only. Reference identities never enter the inference runtime.

Inputs are separate JSON snapshots: predictions, reference relations, approved identity map.
The CLI records hashes of all three; assertions of approval/independence require external review.
"""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .models import Digest, Identifier, Model, Text
from .relationships.models import RelationshipSpec

RULES_VERSION = "c028-edge-precision-1"


class Edge(Model):
    subject_id: Identifier
    object_id: Identifier
    relationship: RelationshipSpec

    @model_validator(mode="after")
    def distinct(self):
        if self.subject_id == self.object_id:
            raise ValueError("Self relationship is not an evaluable edge")
        return self


class Prediction(Edge):
    id: Identifier
    origin: Literal["automatic", "manual"]
    status: Literal["proposed", "confirmed", "rejected"]
    decision_version: int = Field(ge=0)
    confidence_percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


class Predictions(Model):
    dataset_id: Identifier
    algorithm_version: Text
    config_sha256: Digest
    input_sha256: Digest
    generation_threshold: float = Field(ge=0, le=100, allow_inf_nan=False)
    display_threshold: float = Field(ge=0, le=100, allow_inf_nan=False)
    before_human_review: bool
    includes_low_confidence: bool
    complete: bool
    reference_map_used_in_inference: bool
    tuned_on_final_sample: bool
    proposals: tuple[Prediction, ...]

    @model_validator(mode="after")
    def identifiers(self):
        if len({p.id for p in self.proposals}) != len(self.proposals):
            raise ValueError("Duplicate proposal ID")
        return self


class Reference(Model):
    dataset_id: Identifier
    split: Literal["tuning", "test", "final"]
    approved: bool = False
    approval_reference: Text | None = None
    people: tuple[Identifier, ...]
    relationships: tuple[Edge, ...]

    @model_validator(mode="after")
    def people_exist(self):
        if len(set(self.people)) != len(self.people):
            raise ValueError("Duplicate reference person")
        if any(
            e.subject_id not in self.people or e.object_id not in self.people
            for e in self.relationships
        ):
            raise ValueError("Reference endpoint missing from people")
        return self


class IdentityMap(Model):
    dataset_id: Identifier
    approved: bool = False
    approval_reference: Text | None = None
    mention_to_person: dict[Identifier, Identifier]


def key(edge, subject, target):
    """Direction matters; spouse/sibling order does not. No event/identity inference."""
    spec = edge.relationship
    if spec.kind in {"spouse", "sibling"}:
        subject, target = sorted((subject, target))
    return (spec.kind, subject, target, spec.parentage, spec.adoption_basis)


def evaluate(predictions: Predictions, reference: Reference, identities: IdentityMap):
    if len({predictions.dataset_id, reference.dataset_id, identities.dataset_id}) != 1:
        raise ValueError("Dataset IDs differ")
    if any(person not in reference.people for person in identities.mention_to_person.values()):
        raise ValueError("Identity map points outside the reference corpus")
    if not predictions.before_human_review or predictions.reference_map_used_in_inference:
        raise ValueError(
            "Require automatic snapshot before review without reference identity leakage"
        )
    if not predictions.complete or not predictions.includes_low_confidence:
        raise ValueError("Incomplete or display-filtered snapshots cannot measure precision")
    if predictions.tuned_on_final_sample:
        raise ValueError("Final sample was used for tuning; independent acceptance is invalid")
    truth = {key(e, e.subject_id, e.object_id) for e in reference.relationships}
    proposals, unresolved, covered = set(), set(), set()
    excluded = 0
    reviewed_automatic = 0
    for p in predictions.proposals:
        if p.origin != "automatic" or p.status != "proposed" or p.decision_version != 0:
            excluded += 1
            if p.origin == "automatic":
                reviewed_automatic += 1
            continue
        a, b = (
            identities.mention_to_person.get(p.subject_id),
            identities.mention_to_person.get(p.object_id),
        )
        # Missing mapping remains in the denominator. It must never make precision better.
        if a is None or b is None:
            unresolved.add(key(p, "mention:" + p.subject_id, "mention:" + p.object_id))
        else:
            proposals.add(key(p, a, b))
            covered.update((a, b))
    count = len(proposals) + len(unresolved)
    correct = len(proposals & truth)
    precision = correct / count if count else None
    recall = correct / len(truth) if truth else None
    approved = (
        reference.approved
        and bool(reference.approval_reference)
        and identities.approved
        and bool(identities.approval_reference)
        and reference.split == "final"
        and len(reference.people) >= 50
        and reviewed_automatic == 0
    )
    status = (
        "NOT_EVALUATED" if not approved or not count else ("PASS" if precision > 0.75 else "FAIL")
    )
    return {
        "rules_version": RULES_VERSION,
        "dataset_id": reference.dataset_id,
        "split": reference.split,
        "official_9_3": status,
        "correct_proposals": correct,
        "all_automatic_proposals": count,
        "raw_automatic_rows": len(predictions.proposals) - excluded,
        "excluded_manual_or_reviewed_rows": excluded,
        "reviewed_automatic_rows_invalidating_acceptance": reviewed_automatic,
        "unmapped_unique_proposals": len(unresolved),
        "precision": precision,
        "recall": recall,
        "coverage_people": len(covered) / len(reference.people) if reference.people else None,
        "covered_people": len(covered),
        "reference_people": len(reference.people),
        "reference_relations": len(truth),
        "algorithm_version": predictions.algorithm_version,
        "config_sha256": predictions.config_sha256,
        "input_sha256": predictions.input_sha256,
        "generation_threshold": predictions.generation_threshold,
        "display_threshold": predictions.display_threshold,
        "reason": "Independent approved final sample required; empty output never passes"
        if status == "NOT_EVALUATED"
        else "Strict precision > 0.75 on frozen automatic edges",
        "limitations": [
            "Approval and no-tuning attestations require external verification",
            "Unique semantic edges; repeated marriage events are not scored separately",
            "Unknown and biological parentage; foster and explicit adoption are separate",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", required=True, type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--identity-map", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    paths = (args.predictions, args.reference, args.identity_map)
    if args.output and args.output.resolve() in {p.resolve() for p in paths}:
        parser.error("Output must not overwrite an input")
    contents = [p.read_bytes() for p in paths]
    try:
        report = evaluate(
            Predictions.model_validate_json(contents[0]),
            Reference.model_validate_json(contents[1]),
            IdentityMap.model_validate_json(contents[2]),
        )
    except ValueError as exc:
        parser.error(str(exc))
    report["files_sha256"] = {
        name: hashlib.sha256(data).hexdigest()
        for name, data in zip(("predictions", "reference", "identity_map"), contents, strict=True)
    }
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        import os
        import tempfile

        fd, temporary = tempfile.mkstemp(dir=args.output.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(output)
            Path(temporary).replace(args.output)
        finally:
            Path(temporary).unlink(missing_ok=True)
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
