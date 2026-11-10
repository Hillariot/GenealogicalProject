"""Synthetic infrastructure checks, never historical acceptance data."""

import json
import subprocess
import sys

import pytest
from genealogy_matching.relationship_evaluation import (
    Edge,
    IdentityMap,
    Prediction,
    Predictions,
    Reference,
    evaluate,
)
from genealogy_matching.relationships import RelationshipSpec


def fixture(kind="parent", **changes):
    spec = RelationshipSpec(kind=kind)
    edge = Edge(subject_id="p1", object_id="p2", relationship=spec)
    prediction = Prediction(
        id="r1",
        subject_id="m1",
        object_id="m2",
        relationship=spec,
        origin="automatic",
        status="proposed",
        decision_version=0,
        confidence_percent=1,
    )
    inputs = dict(
        dataset_id="synthetic",
        algorithm_version="synthetic-only",
        config_sha256="a" * 64,
        input_sha256="b" * 64,
        generation_threshold=0,
        display_threshold=35,
        before_human_review=True,
        includes_low_confidence=True,
        complete=True,
        reference_map_used_in_inference=False,
        tuned_on_final_sample=False,
        proposals=(prediction,),
    )
    inputs.update(changes)
    return (
        Predictions(**inputs),
        Reference(
            dataset_id="synthetic",
            split="test",
            people=("p1", "p2", "p3", "p4"),
            relationships=(edge,),
        ),
        IdentityMap(
            dataset_id="synthetic",
            approved=True,
            approval_reference="synthetic fixture",
            mention_to_person={"m1": "p1", "m2": "p2", "m3": "p3", "m4": "p4"},
        ),
    )


@pytest.mark.parametrize("kind", ["parent", "adoptive_parent", "spouse", "sibling"])
def test_direction_and_symmetry(kind):
    p, r, m = fixture(kind)
    reverse = p.proposals[0].model_copy(update={"subject_id": "m2", "object_id": "m1"})
    result = evaluate(p.model_copy(update={"proposals": (reverse,)}), r, m)
    assert result["correct_proposals"] == (1 if kind in {"spouse", "sibling"} else 0)
    assert result["official_9_3"] == "NOT_EVALUATED"


def test_low_scores_wrong_and_unmapped_all_remain_in_denominator():
    p, r, m = fixture()
    wrong = p.proposals[0].model_copy(
        update={"id": "wrong", "object_id": "m3", "confidence_percent": 0}
    )
    unmapped = wrong.model_copy(update={"id": "unknown", "subject_id": "unknown"})
    result = evaluate(p.model_copy(update={"proposals": (*p.proposals, wrong, unmapped)}), r, m)
    assert result["all_automatic_proposals"] == 3
    assert result["precision"] == 1 / 3 and result["unmapped_unique_proposals"] == 1


def test_symmetric_duplicates_and_identity_aliases_do_not_double_count():
    p, r, m = fixture("spouse")
    reverse = p.proposals[0].model_copy(
        update={"id": "reverse", "subject_id": "m2", "object_id": "m1"}
    )
    result = evaluate(p.model_copy(update={"proposals": (*p.proposals, reverse)}), r, m)
    assert result["raw_automatic_rows"] == 2 and result["all_automatic_proposals"] == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"origin": "manual"},
        {"status": "confirmed"},
        {"status": "rejected"},
        {"decision_version": 1},
    ],
)
def test_manual_and_reviewed_not_quality(patch):
    p, r, m = fixture()
    result = evaluate(
        p.model_copy(update={"proposals": (p.proposals[0].model_copy(update=patch),)}), r, m
    )
    assert result["excluded_manual_or_reviewed_rows"] == 1
    assert result["precision"] is None and result["official_9_3"] == "NOT_EVALUATED"


@pytest.mark.parametrize(
    "spec",
    [
        RelationshipSpec(kind="adoptive_parent", adoption_basis="explicit_adoption"),
        RelationshipSpec(kind="parent", parentage="biological"),
    ],
)
def test_qualifiers_do_not_match_unknown_parent(spec):
    p, r, m = fixture()
    p = p.model_copy(
        update={"proposals": (p.proposals[0].model_copy(update={"relationship": spec}),)}
    )
    assert evaluate(p, r, m)["correct_proposals"] == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("before_human_review", False),
        ("includes_low_confidence", False),
        ("complete", False),
        ("reference_map_used_in_inference", True),
        ("tuned_on_final_sample", True),
    ],
)
def test_invalid_independence_and_filtered_export_rejected(field, value):
    p, r, m = fixture()
    with pytest.raises(ValueError):
        evaluate(p.model_copy(update={field: value}), r, m)


def test_strict_threshold_empty_and_approval_gate():
    p, r, m = fixture()
    people = tuple(f"p{i}" for i in range(1, 51))
    r = r.model_copy(
        update={
            "people": people,
            "split": "final",
            "approved": True,
            "approval_reference": "synthetic test only",
        }
    )
    proposals = tuple(
        p.proposals[0].model_copy(update={"id": f"r{i}", "object_id": f"m{i}"}) for i in range(2, 6)
    )
    m = m.model_copy(update={"mention_to_person": {f"m{i}": f"p{i}" for i in range(1, 6)}})
    truth = tuple(
        Edge(subject_id="p1", object_id=f"p{i}", relationship=RelationshipSpec(kind="parent"))
        for i in range(2, 5)
    )
    assert (
        evaluate(
            p.model_copy(update={"proposals": proposals}),
            r.model_copy(update={"relationships": truth}),
            m,
        )["official_9_3"]
        == "FAIL"
    )
    assert evaluate(p, r, m)["official_9_3"] == "PASS"
    assert evaluate(p.model_copy(update={"proposals": ()}), r, m)["official_9_3"] == "NOT_EVALUATED"
    assert (
        evaluate(p, r.model_copy(update={"approved": False}), m)["official_9_3"] == "NOT_EVALUATED"
    )


def test_cli_hashes_inputs_and_preserves_files(tmp_path):
    p, r, m = fixture()
    paths = []
    for name, value in [("predictions", p), ("reference", r), ("identity-map", m)]:
        path = tmp_path / (name + ".json")
        path.write_text(value.model_dump_json(), encoding="utf-8")
        paths.append(path)
    before = [path.read_bytes() for path in paths]
    output = tmp_path / "result.json"
    command = [
        sys.executable,
        "-m",
        "genealogy_matching.relationship_evaluation",
        "--predictions",
        str(paths[0]),
        "--reference",
        str(paths[1]),
        "--identity-map",
        str(paths[2]),
        "--output",
        str(output),
    ]
    run = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["official_9_3"] == "NOT_EVALUATED" and len(result["files_sha256"]) == 3
    assert before == [path.read_bytes() for path in paths]
    run = subprocess.run(command[:-1] + [str(paths[0])], capture_output=True, text=True, timeout=30)
    assert run.returncode != 0 and before == [path.read_bytes() for path in paths]


def test_rejected_mistakes_cannot_be_filtered_out_to_obtain_official_pass():
    p, r, m = fixture()
    r = r.model_copy(
        update={
            "people": tuple(f"p{i}" for i in range(1, 51)),
            "split": "final",
            "approved": True,
            "approval_reference": "synthetic fixture only",
        }
    )
    rejected = p.proposals[0].model_copy(
        update={"id": "rejected", "status": "rejected", "decision_version": 1}
    )
    result = evaluate(p.model_copy(update={"proposals": (*p.proposals, rejected)}), r, m)
    assert result["precision"] == 1
    assert result["official_9_3"] == "NOT_EVALUATED"
    assert result["reviewed_automatic_rows_invalidating_acceptance"] == 1
