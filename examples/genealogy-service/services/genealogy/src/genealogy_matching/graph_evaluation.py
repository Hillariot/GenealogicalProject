"""Offline C-04.6 acceptance only; never imported by matching/inference/graph runtime.

Reference identities remain in this module. Attestations require external customer review.
"""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .models import Digest, Identifier, MatchingDataset, Model, Text
from .relationship_evaluation import IdentityMap, Prediction, Predictions, Reference, evaluate, key
from .relationships.models import digest

RULES_VERSION = "c046-distinct-people-and-c028-edges-1"
NORMALIZATION = (
    "exact-offline-identity-map; directed-parent; symmetric-spouse-sibling; semantic-edge-dedup"
)


class PeopleSnapshot(Model):
    dataset_id: Identifier
    before_human_review: bool
    complete: bool
    datasets: tuple[MatchingDataset, ...]

    @model_validator(mode="after")
    def unique_occurrences(self):
        ids = [m.id for d in self.datasets for m in d.mentions]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate extracted occurrence ID")
        return self


def automatic_people(dataset_id: str, datasets: tuple[MatchingDataset, ...]):
    """Export actual extraction output only; no reference or identity map argument."""
    return PeopleSnapshot(
        dataset_id=dataset_id, datasets=datasets, before_human_review=True, complete=True
    )


class FileRecord(Model):
    role: Literal[
        "people",
        "predictions",
        "reference",
        "identity_map",
        "image",
        "ocr",
        "extraction",
        "inference",
    ]
    path: Text
    sha256: Digest
    artifact_id: Identifier | None = None


class EvaluationManifest(Model):
    dataset_id: Identifier
    code_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    rules_version: Literal["c046-distinct-people-and-c028-edges-1"] = RULES_VERSION
    normalization: Literal[
        "exact-offline-identity-map; directed-parent; symmetric-spouse-sibling; semantic-edge-dedup"
    ] = NORMALIZATION
    algorithm_versions: dict[str, Text]
    configuration: dict
    config_sha256: Digest
    frozen_before_reference_access: bool
    freeze_reference: Text | None = None
    independent_customer_sample: bool
    independence_reference: Text | None = None
    real_document_images: bool
    reference_tree_confirmed: bool
    split: Literal["development", "tuning", "final"]
    files: tuple[FileRecord, ...]

    @model_validator(mode="after")
    def coherent(self):
        if not {"C-01", "C-02", "C-04", "OCR", "extraction"} <= self.algorithm_versions.keys():
            raise ValueError("Freeze C-01/C-02/C-04/OCR/extraction versions")
        if (
            not {
                "C-01",
                "C-02",
                "C-04",
                "OCR",
                "extraction",
                "generation_threshold",
                "display_threshold",
            }
            <= self.configuration.keys()
        ):
            raise ValueError("Configuration must freeze every pipeline stage")
        if digest(self.configuration) != self.config_sha256:
            raise ValueError("Configuration fingerprint mismatch")
        if len({f.path for f in self.files}) != len(self.files):
            raise ValueError("Duplicate manifest path")
        artifacts = [
            (f.role, f.artifact_id)
            for f in self.files
            if f.role in {"ocr", "extraction", "inference"}
        ]
        if any(aid is None for _, aid in artifacts) or len(set(artifacts)) != len(artifacts):
            raise ValueError("OCR/extraction/inference entries need unique artifact IDs")
        for role in ("people", "predictions", "reference", "identity_map"):
            if sum(f.role == role for f in self.files) != 1:
                raise ValueError("Require exactly one " + role)
        return self

    @property
    def input_sha256(self):
        return digest(
            [
                f.model_dump(mode="json")
                for f in self.files
                if f.role in {"image", "ocr", "extraction"}
            ]
        )


def automatic_predictions(dataset_id, results, manifest):
    """Export every original C-02 run, including zero-result runs and low scores."""
    from .relationships.inference_models import InferenceResult

    if not results:
        raise ValueError("Require the complete frozen C-02 run set, including zero-result runs")
    rows = []
    for raw in results:
        result = InferenceResult.model_validate(raw.model_dump())
        if result.truncated:
            raise ValueError("Truncated C-02 run cannot measure acceptance")
        if result.config.model_dump(mode="json") != manifest.configuration.get("C-02"):
            raise ValueError("C-02 run configuration differs from frozen manifest")
        if result.algorithm_version != manifest.algorithm_versions["C-02"]:
            raise ValueError("C-02 run algorithm differs from frozen manifest")
        for proposal in result.proposals:
            if not proposal.subject.mention_id or not proposal.object.mention_id:
                raise ValueError("Automatic evaluation requires extraction occurrence endpoints")
            rows.append(
                Prediction(
                    id=proposal.id,
                    subject_id=proposal.subject.mention_id,
                    object_id=proposal.object.mention_id,
                    relationship=proposal.relationship,
                    origin="automatic",
                    status="proposed",
                    decision_version=0,
                    confidence_percent=proposal.confidence_percent,
                )
            )
    return Predictions(
        dataset_id=dataset_id,
        algorithm_version=manifest.algorithm_versions["C-02"],
        config_sha256=manifest.config_sha256,
        input_sha256=manifest.input_sha256,
        generation_threshold=0,
        display_threshold=manifest.configuration["display_threshold"],
        before_human_review=True,
        includes_low_confidence=True,
        complete=True,
        reference_map_used_in_inference=False,
        tuned_on_final_sample=False,
        proposals=tuple(rows),
    )


def unavailable_report(
    reason="Independent customer images, 50-person truth/tree and identity map not supplied",
):
    return {
        "rules_version": RULES_VERSION,
        "official_acceptance": "NOT_EVALUATED",
        "criteria": {
            "9.1": "NOT_EVALUATED",
            "9.2": "NOT_EVALUATED",
            "9.3": "NOT_EVALUATED",
            "9.4": "NOT_EVALUATED",
        },
        "reference_people": None,
        "correctly_identified_distinct_people": None,
        "person_detection_rate": None,
        "person_detection_percentage": None,
        "all_automatic_relationships": None,
        "correct_automatic_relationships": None,
        "relationship_precision": None,
        "reasons": [reason],
    }


def assess(
    people: PeopleSnapshot,
    predictions: Predictions,
    reference: Reference,
    identities: IdentityMap,
    manifest: EvaluationManifest,
):
    """Arithmetic over supplied validated models; CLI additionally verifies every input byte."""
    people = PeopleSnapshot.model_validate(people.model_dump())
    manifest = EvaluationManifest.model_validate(manifest.model_dump())
    if (
        len(
            {
                people.dataset_id,
                predictions.dataset_id,
                reference.dataset_id,
                identities.dataset_id,
                manifest.dataset_id,
            }
        )
        != 1
    ):
        raise ValueError("Dataset IDs differ")
    if (
        predictions.config_sha256 != manifest.config_sha256
        or predictions.input_sha256 != manifest.input_sha256
    ):
        raise ValueError("Frozen prediction config/input fingerprint mismatch")
    if predictions.algorithm_version != manifest.algorithm_versions["C-02"]:
        raise ValueError("Prediction algorithm differs from frozen C-02")
    for field, value in (
        ("generation_threshold", predictions.generation_threshold),
        ("display_threshold", predictions.display_threshold),
    ):
        if manifest.configuration.get(field) != value:
            raise ValueError("Unfrozen " + field)
    if predictions.generation_threshold != 0:
        raise ValueError("Existing C-02 emits all scores: generation_threshold must be zero")
    # Existing C-02 evaluator rejects post-review, truncated and reference-contaminated runs.
    edges = evaluate(predictions, reference, identities)
    mentions = {m.id for d in people.datasets for m in d.mentions}
    if any(
        p.subject_id not in mentions or p.object_id not in mentions
        for p in predictions.proposals
        if p.origin == "automatic"
    ):
        raise ValueError("Automatic relationship endpoint absent from extraction snapshot")
    detected = {
        identities.mention_to_person[mid] for mid in mentions if mid in identities.mention_to_person
    }
    total = len(reference.people)
    correct = len(detected)
    rate = correct / total if total else None
    reasons = []
    if not (
        manifest.independent_customer_sample
        and manifest.independence_reference
        and manifest.frozen_before_reference_access
        and manifest.freeze_reference
        and manifest.real_document_images
        and manifest.reference_tree_confirmed
        and manifest.split == "final"
        and reference.split == "final"
        and reference.approved
        and reference.approval_reference
        and identities.approved
        and identities.approval_reference
        and total >= 50
    ):
        reasons.append(
            "Independent approved final images/tree/map, >=50 people and pre-reference freeze required"
        )
    if not people.complete or not people.before_human_review:
        reasons.append("People snapshot incomplete or after human review")
    if any(
        d.identities or d.hypotheses or any(m.person_id for m in d.mentions)
        for d in people.datasets
    ):
        reasons.append("People snapshot contains identity review/enrichment")
    if edges["reviewed_automatic_rows_invalidating_acceptance"]:
        reasons.append("Automatic rows reviewed: restore original immutable pre-review output")
    roles = {f.role for f in manifest.files}
    if not {"image", "ocr", "extraction", "inference"} <= roles:
        reasons.append("Real image/OCR/extraction/inference materials absent from manifest")
    artifact_hashes = {(f.role, f.artifact_id): f.sha256 for f in manifest.files if f.artifact_id}
    for ds in people.datasets:
        if ds.input_status != "available":
            reasons.append("Stale extraction snapshot")
        if (
            not ds.extraction_version_id
            or not ds.artifact_sha256
            or artifact_hashes.get(("extraction", ds.extraction_version_id)) != ds.artifact_sha256
        ):
            reasons.append("Extraction version/checksum not bound to material manifest")
        for version in ds.inputs:
            if artifact_hashes.get(("ocr", version.id)) != version.sha256:
                reasons.append("OCR version/checksum not bound to material manifest")
    ready = not reasons
    n, c = edges["all_automatic_proposals"], edges["correct_proposals"]
    person_status = (
        "NOT_EVALUATED" if not ready else ("PASS" if 4 * correct >= 3 * total else "FAIL")
    )
    edge_status = "NOT_EVALUATED" if not ready else ("PASS" if n > 0 and 4 * c > 3 * n else "FAIL")
    criteria = {
        "9.1": "PASS" if ready else "NOT_EVALUATED",
        "9.2": person_status,
        "9.3": edge_status,
        "9.4": "PASS" if ready else "NOT_EVALUATED",
    }
    if ready and person_status == "FAIL":
        reasons.append(
            "Fewer than ceil(0.75 * reference_people) distinct people detected (38 for 50)"
        )
    if ready and edge_status == "FAIL":
        reasons.append("Require nonempty automatic output and precision strictly greater than 0.75")
    truth = {key(e, e.subject_id, e.object_id) for e in reference.relationships}
    diagnostics = {}
    seen = set()
    for p in predictions.proposals:
        if p.origin != "automatic" or p.status != "proposed" or p.decision_version:
            continue
        a, b = (
            identities.mention_to_person.get(p.subject_id),
            identities.mention_to_person.get(p.object_id),
        )
        semantic = key(
            p,
            ("person", a) if a is not None else ("mention", p.subject_id),
            ("person", b) if b is not None else ("mention", p.object_id),
        )
        if semantic in seen:
            continue
        seen.add(semantic)
        if a is None or b is None:
            error = "unmapped_identity"
        elif key(p, a, b) in truth:
            continue
        elif p.relationship.kind in {"parent", "adoptive_parent"} and key(p, b, a) in truth:
            error = "wrong_direction"
        elif any({t[1], t[2]} == {a, b} and t[0] != p.relationship.kind for t in truth):
            error = "wrong_type"
        elif any(t[:3] == key(p, a, b)[:3] for t in truth):
            error = "wrong_qualifier"
        else:
            error = "wrong_endpoints_or_unsupported"
        diagnostics[error] = diagnostics.get(error, 0) + 1
    return {
        "rules_version": RULES_VERSION,
        "official_acceptance": "NOT_EVALUATED"
        if not ready
        else ("PASS" if person_status == edge_status == "PASS" else "FAIL"),
        "criteria": criteria,
        "reference_people": total,
        "correctly_identified_distinct_people": correct,
        "person_detection_rate": rate,
        "person_detection_percentage": None if rate is None else 100 * rate,
        "all_automatic_relationships": n,
        "correct_automatic_relationships": c,
        "relationship_precision": edges["precision"],
        "relationship_errors": diagnostics,
        "ocr_extraction": {
            "text_versions": len({v.id for d in people.datasets for v in d.inputs}),
            "extracted_mentions": len(mentions),
            "facts": sum(len(d.facts) for d in people.datasets),
            "distinct_mapped_people": correct,
            "unmapped_mentions": len(mentions - identities.mention_to_person.keys()),
            "ocr_accuracy": "NOT_EVALUATED; requires separate OCR ground truth",
        },
        "edge_evaluation": edges,
        "manifest": manifest.model_dump(mode="json"),
        "reasons": sorted(set(reasons)),
        "limitations": [
            "Customer independence/approval/freeze attestations require external review; hashes do not prove origin",
            "Detection measures extraction occurrence coverage, not automatic identity merging",
            "Repeated marriage events deduplicate by C-02 semantic-edge policy; event accuracy separate",
        ],
    }


def markdown(report):
    def show(value):
        return "NOT_EVALUATED" if value is None else str(value)

    summary = (
        "# C-04.6 offline evaluation\n\n"
        + "Official acceptance: "
        + report["official_acceptance"]
        + "\n\n"
        + "| Criterion | Status |\n| --- | --- |\n"
        + "".join(f"| Р вЂ™Р’В§{k} | {v} |\n" for k, v in report["criteria"].items())
        + "\nReference people: "
        + show(report["reference_people"])
        + "\n\nCorrect distinct people: "
        + show(report["correctly_identified_distinct_people"])
        + "\n\nDetection percentage: "
        + show(report["person_detection_percentage"])
        + "\n\nAutomatic/correct relationships: "
        + show(report["all_automatic_relationships"])
        + "/"
        + show(report["correct_automatic_relationships"])
        + "\n\nRelationship precision: "
        + show(report["relationship_precision"])
        + "\n\n"
        + "\n".join("- " + r for r in report["reasons"])
        + "\n"
    )
    errors = report.get("relationship_errors", {})
    summary += "\n## Relationship diagnostics\n\n| Error | Unique edges |\n| --- | --- |\n"
    summary += "".join(f"| {name} | {count} |\n" for name, count in sorted(errors.items()))
    if not errors:
        summary += "\nNo measured relationship errors, or evaluation unavailable.\n"
    if "ocr_extraction" in report:
        summary += (
            "\n## OCR/extraction\n\n```json\n"
            + json.dumps(report["ocr_extraction"], ensure_ascii=False, sort_keys=True, indent=2)
            + "\n```\n"
        )
    if "manifest" in report:
        manifest = report["manifest"]
        summary += "\n## Frozen evidence\n\nGit revision: " + manifest["code_revision"]
        summary += "\n\nConfig SHA-256: " + manifest["config_sha256"]
        summary += "\n\nManifest SHA-256: " + report.get("manifest_sha256", "not loaded from bytes")
        summary += (
            "\n\n```json\n"
            + json.dumps(
                manifest["algorithm_versions"], ensure_ascii=False, sort_keys=True, indent=2
            )
            + "\n```\n"
        )
        summary += "\nIndependence, completeness and approval attestations require external customer verification.\n"
    return summary


def _atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        Path(name).replace(path)
    finally:
        Path(name).unlink(missing_ok=True)


def load_evaluation(path):
    path = path.resolve()
    manifest_bytes = path.read_bytes()
    manifest = EvaluationManifest.model_validate_json(manifest_bytes)
    contents, protected, artifacts, runs = {}, {path}, {}, []
    for entry in manifest.files:
        relative = Path(entry.path)
        target = (path.parent / relative).resolve()
        if relative.is_absolute() or not target.is_relative_to(path.parent) or target in protected:
            raise ValueError("Manifest path must be unique and stay within its directory")
        raw = target.read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry.sha256:
            raise ValueError("File fingerprint mismatch: " + entry.role)
        protected.add(target)
        if entry.role == "inference":
            from .relationships.inference_models import InferenceResult

            runs.append(InferenceResult.model_validate_json(raw))
        if entry.role == "extraction":
            artifacts[entry.artifact_id] = raw
        if entry.role in {"people", "predictions", "reference", "identity_map"}:
            contents[entry.role] = raw
    people = PeopleSnapshot.model_validate_json(contents["people"])
    from .adapters import from_extraction

    for dataset in people.datasets:
        raw = artifacts.get(dataset.extraction_version_id)
        if raw is None:
            raise ValueError("Extraction envelope unavailable")
        envelope = json.loads(raw)
        if (
            not isinstance(envelope, dict)
            or "data" not in envelope
            or envelope.get("stage") != "extraction"
            or envelope.get("schema_version") != "1.0"
            or envelope.get("artifact_version_id") != dataset.extraction_version_id
        ):
            raise ValueError("Extraction envelope version/stage mismatch")
        reconstructed = from_extraction(
            envelope["data"], extraction_version_id=dataset.extraction_version_id
        )
        version = reconstructed.inputs[0]
        if (
            envelope.get("input_version_id") != version.id
            or envelope.get("document_id") != version.document_id
            or envelope.get("page_id") != version.page_id
        ):
            raise ValueError("Extraction envelope source identity mismatch")
        exclude = {"artifact_sha256", "source_snapshot"}
        if dataset.model_dump(exclude=exclude) != reconstructed.model_dump(exclude=exclude):
            raise ValueError("People snapshot differs from actual extraction output")
    predictions = Predictions.model_validate_json(contents["predictions"])
    if runs:
        expected = automatic_predictions(manifest.dataset_id, runs, manifest)
        auto = tuple(p for p in predictions.proposals if p.origin == "automatic")
        if sorted(p.model_dump_json() for p in auto) != sorted(
            p.model_dump_json() for p in expected.proposals
        ):
            raise ValueError("Automatic proposals differ from complete frozen C-02 runs")
    report = assess(
        people,
        predictions,
        Reference.model_validate_json(contents["reference"]),
        IdentityMap.model_validate_json(contents["identity_map"]),
        manifest,
    )
    report["manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
    return report, protected


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="Absent manifest reports NOT_EVALUATED")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--markdown", type=Path)
    args = parser.parse_args(argv)
    try:
        report, protected = (
            load_evaluation(args.manifest) if args.manifest else (unavailable_report(), set())
        )
        outputs = [p.resolve() for p in (args.output, args.markdown) if p is not None]
        if len(set(outputs)) != len(outputs) or any(p in protected for p in outputs):
            raise ValueError("Outputs must be distinct and cannot overwrite inputs")
        data = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.output:
            _atomic(args.output.resolve(), data)
        else:
            print(data, end="")
        if args.markdown:
            _atomic(args.markdown.resolve(), markdown(report))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
