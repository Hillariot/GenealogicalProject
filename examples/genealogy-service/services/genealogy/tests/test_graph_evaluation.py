"""Synthetic evaluator arithmetic/security checks, never a customer control corpus."""

import hashlib
import json
import subprocess
import sys

import pytest
from genealogy_matching.graph_evaluation import (
    EvaluationManifest,
    FileRecord,
    assess,
    automatic_people,
    automatic_predictions,
    load_evaluation,
    main,
    unavailable_report,
)
from genealogy_matching.models import MatchingDataset
from genealogy_matching.relationship_evaluation import (
    Edge,
    IdentityMap,
    Prediction,
    Predictions,
    Reference,
)
from genealogy_matching.relationships import RelationshipSpec
from genealogy_matching.relationships.models import digest
from test_graph_scale import synthetic


def case(detected=38, correct=4, proposed=5):
    ds = synthetic(50).datasets[0]
    ds = MatchingDataset.model_validate(
        {
            **ds.model_dump(),
            "identities": (),
            "extraction_version_id": "extracted-v1",
            "artifact_sha256": hashlib.sha256(b"extraction").hexdigest(),
        }
    )
    people = automatic_people("synthetic-evaluator-test", (ds,))
    config = {"generation_threshold": 0, "display_threshold": 35, "weights": {"frozen": 1}}
    config.update({stage: {} for stage in ("C-01", "C-02", "C-04", "OCR", "extraction")})
    files = [
        FileRecord(role=role, path=role + ".json", sha256="a" * 64)
        for role in ("people", "predictions", "reference", "identity_map")
    ]
    files += [
        FileRecord(role="image", path="image.png", sha256=hashlib.sha256(b"image").hexdigest()),
        FileRecord(
            role="ocr", path="ocr.txt", artifact_id=ds.inputs[0].id, sha256=ds.inputs[0].sha256
        ),
        FileRecord(
            role="extraction",
            path="extraction.json",
            artifact_id=ds.extraction_version_id,
            sha256=ds.artifact_sha256,
        ),
    ]
    files.append(
        FileRecord(role="inference", path="inference.json", artifact_id="run-1", sha256="a" * 64)
    )
    manifest = EvaluationManifest(
        dataset_id=people.dataset_id,
        code_revision="0" * 40,
        algorithm_versions={
            k: "synthetic-v1" for k in ("C-01", "C-02", "C-04", "OCR", "extraction")
        },
        configuration=config,
        config_sha256=digest(config),
        frozen_before_reference_access=True,
        freeze_reference="synthetic-test-only",
        independent_customer_sample=True,
        independence_reference="synthetic-test-only",
        real_document_images=True,
        reference_tree_confirmed=True,
        split="final",
        files=tuple(files),
    )
    edges = tuple(
        Edge(subject_id="p0", object_id=f"p{i + 1}", relationship=RelationshipSpec(kind="parent"))
        for i in range(correct)
    )
    predictions = Predictions(
        dataset_id=people.dataset_id,
        algorithm_version="synthetic-v1",
        config_sha256=manifest.config_sha256,
        input_sha256=manifest.input_sha256,
        generation_threshold=0,
        display_threshold=35,
        before_human_review=True,
        includes_low_confidence=True,
        complete=True,
        reference_map_used_in_inference=False,
        tuned_on_final_sample=False,
        proposals=tuple(
            Prediction(
                id=f"r{i}",
                subject_id="s-m0",
                object_id=f"s-m{i + 1}",
                relationship=RelationshipSpec(kind="parent"),
                origin="automatic",
                status="proposed",
                decision_version=0,
                confidence_percent=0,
            )
            for i in range(proposed)
        ),
    )
    ref = Reference(
        dataset_id=people.dataset_id,
        split="final",
        approved=True,
        approval_reference="synthetic-test-only",
        people=tuple(f"p{i}" for i in range(50)),
        relationships=edges,
    )
    ids = IdentityMap(
        dataset_id=people.dataset_id,
        approved=True,
        approval_reference="synthetic-test-only",
        mention_to_person={f"s-m{i}": f"p{i}" for i in range(detected)},
    )
    return people, predictions, ref, ids, manifest


@pytest.mark.parametrize("detected,status", [(37, "FAIL"), (38, "PASS"), (50, "PASS"), (0, "FAIL")])
def test_distinct_detection_50_boundary(detected, status):
    result = assess(*case(detected=detected))
    assert result["criteria"]["9.2"] == status
    assert result["correctly_identified_distinct_people"] == detected
    assert result["person_detection_rate"] == detected / 50


def test_ocr_aliases_and_gold_only_people_never_inflate_detection():
    people, p, ref, ids, m = case()
    ids = ids.model_copy(
        update={"mention_to_person": {"s-m0": "p0", "s-m1": "p0", "not-extracted": "p49"}}
    )
    result = assess(people, p, ref, ids, m)
    assert result["correctly_identified_distinct_people"] == 1
    assert result["ocr_extraction"]["extracted_mentions"] == 50


@pytest.mark.parametrize(
    "correct,n,status", [(3, 4, "FAIL"), (4, 5, "PASS"), (0, 0, "FAIL"), (0, 1, "FAIL")]
)
def test_strict_precision_and_empty_denominator(correct, n, status):
    result = assess(*case(correct=correct, proposed=n))
    assert result["criteria"]["9.3"] == status
    assert result["all_automatic_relationships"] == n


@pytest.mark.parametrize(
    "field,value",
    [
        ("independent_customer_sample", False),
        ("freeze_reference", None),
        ("split", "tuning"),
        ("real_document_images", False),
        ("reference_tree_confirmed", False),
    ],
)
def test_independence_gates(field, value):
    people, p, ref, ids, m = case()
    result = assess(people, p, ref, ids, m.model_copy(update={field: value}))
    assert result["official_acceptance"] == "NOT_EVALUATED"


@pytest.mark.parametrize("field", ["complete", "before_human_review"])
def test_people_review_and_completeness_gate(field):
    people, p, ref, ids, m = case()
    assert (
        assess(people.model_copy(update={field: False}), p, ref, ids, m)["criteria"]["9.2"]
        == "NOT_EVALUATED"
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("complete", False),
        ("includes_low_confidence", False),
        ("before_human_review", False),
        ("reference_map_used_in_inference", True),
        ("tuned_on_final_sample", True),
    ],
)
def test_incomplete_or_contaminated_automatic_output_rejected(field, value):
    people, p, ref, ids, m = case()
    with pytest.raises(ValueError):
        assess(people, p.model_copy(update={field: value}), ref, ids, m)


def test_reviewed_automatic_cannot_hide_mistakes_manual_excluded():
    people, p, ref, ids, m = case()
    rows = (
        *p.proposals[:-1],
        p.proposals[-1].model_copy(update={"status": "rejected", "decision_version": 1}),
    )
    result = assess(people, p.model_copy(update={"proposals": rows}), ref, ids, m)
    assert result["official_acceptance"] == "NOT_EVALUATED"
    manual = p.proposals[-1].model_copy(update={"origin": "manual"})
    result = assess(
        people, p.model_copy(update={"proposals": (*p.proposals[:-1], manual)}), ref, ids, m
    )
    assert result["all_automatic_relationships"] == 4


@pytest.mark.parametrize(
    "kind,expected",
    [("parent", "wrong_direction"), ("adoptive_parent", "wrong_type"), ("sibling", "wrong_type")],
)
def test_direction_and_type_diagnostics(kind, expected):
    people, p, ref, ids, m = case(correct=1, proposed=1)
    row = p.proposals[0].model_copy(
        update={
            "subject_id": "s-m1",
            "object_id": "s-m0",
            "relationship": RelationshipSpec(kind=kind),
        }
    )
    result = assess(people, p.model_copy(update={"proposals": (row,)}), ref, ids, m)
    assert result["relationship_errors"] == {expected: 1}


@pytest.mark.parametrize("kind", ["spouse", "sibling"])
def test_symmetric_aliases_multiple_historical_events_deduplicate(kind):
    people, p, ref, ids, m = case(correct=1, proposed=1)
    spec = RelationshipSpec(kind=kind)
    rows = (
        p.proposals[0].model_copy(update={"relationship": spec}),
        p.proposals[0].model_copy(
            update={
                "id": "reverse",
                "subject_id": "s-m1",
                "object_id": "s-m0",
                "relationship": spec,
            }
        ),
    )
    ref = ref.model_copy(
        update={"relationships": (ref.relationships[0].model_copy(update={"relationship": spec}),)}
    )
    result = assess(people, p.model_copy(update={"proposals": rows}), ref, ids, m)
    assert result["all_automatic_relationships"] == result["correct_automatic_relationships"] == 1


def test_unknown_endpoint_and_unfrozen_config_rejected():
    people, p, ref, ids, m = case()
    with pytest.raises(ValueError, match="endpoint"):
        assess(
            people,
            p.model_copy(
                update={
                    "proposals": (p.proposals[0].model_copy(update={"subject_id": "fabricated"}),)
                }
            ),
            ref,
            ids,
            m,
        )
    with pytest.raises(ValueError, match="fingerprint"):
        assess(people, p.model_copy(update={"config_sha256": "b" * 64}), ref, ids, m)
    with pytest.raises(ValueError, match="Configuration"):
        assess(people, p, ref, ids, m.model_copy(update={"configuration": {}}))


def files(tmp_path):
    people, p, ref, ids, m = case()
    from genealogy_extraction import BaselineExtractor, ExtractionRequest
    from genealogy_matching.adapters import from_extraction

    result = BaselineExtractor().extract(
        ExtractionRequest(
            document_id="doc",
            page_id="page",
            source_id="src",
            input_version_id="ocr-v1",
            text="\n".join(["Иван Иванович Иванов."] * 50),
        )
    )
    assert len(result.mentions) == 50
    envelope = {
        "schema_version": "1.0",
        "stage": "extraction",
        "document_id": "doc",
        "page_id": "page",
        "artifact_version_id": "extracted-v1",
        "input_version_id": "ocr-v1",
        "data": result.model_dump(mode="json"),
    }
    raw = json.dumps(envelope, ensure_ascii=False).encode()
    ds = from_extraction(result, extraction_version_id="extracted-v1")
    ds = ds.model_copy(update={"artifact_sha256": hashlib.sha256(raw).hexdigest()})
    people = automatic_people(people.dataset_id, (ds,))
    remap = {f"s-m{i}": mention.id for i, mention in enumerate(ds.mentions)}
    ids = ids.model_copy(
        update={
            "mention_to_person": {remap[mid]: pid for mid, pid in ids.mention_to_person.items()}
        }
    )
    p = p.model_copy(
        update={
            "proposals": tuple(
                row.model_copy(
                    update={"subject_id": remap[row.subject_id], "object_id": remap[row.object_id]}
                )
                for row in p.proposals
            )
        }
    )
    entries = tuple(
        f.model_copy(update={"artifact_id": "ocr-v1", "sha256": ds.inputs[0].sha256})
        if f.role == "ocr"
        else f.model_copy(update={"sha256": hashlib.sha256(raw).hexdigest()})
        if f.role == "extraction"
        else f
        for f in m.files
    )
    m = m.model_copy(update={"files": entries})
    p = p.model_copy(update={"input_sha256": m.input_sha256})
    from genealogy_matching.relationships import build_context, infer_relationships

    inferred = infer_relationships(build_context(ds))
    config = {**m.configuration, "C-02": inferred.config.model_dump(mode="json")}
    m = m.model_copy(
        update={
            "configuration": config,
            "config_sha256": digest(config),
            "algorithm_versions": {**m.algorithm_versions, "C-02": inferred.algorithm_version},
        }
    )
    p = automatic_predictions(people.dataset_id, (inferred,), m)
    contents = {
        "people": people.model_dump_json().encode(),
        "predictions": p.model_dump_json().encode(),
        "reference": ref.model_dump_json().encode(),
        "identity_map": ids.model_dump_json().encode(),
        "image": b"image",
        "ocr": people.datasets[0].inputs[0].text.encode(),
        "extraction": raw,
        "inference": inferred.model_dump_json().encode(),
    }
    entries = []
    for f in m.files:
        data = contents[f.role]
        (tmp_path / f.path).write_bytes(data)
        entries.append(f.model_copy(update={"sha256": hashlib.sha256(data).hexdigest()}))
    m = m.model_copy(update={"files": tuple(entries)})
    path = tmp_path / "manifest.json"
    path.write_text(m.model_dump_json(), encoding="utf-8")
    return path


def test_cli_sha_roundtrip_reproducible_json_markdown(tmp_path):
    path = files(tmp_path)
    a = tmp_path / "report.json"
    b = tmp_path / "report.md"
    main(["--manifest", str(path), "--output", str(a), "--markdown", str(b)])
    raw = a.read_bytes()
    main(["--manifest", str(path), "--output", str(a), "--markdown", str(b)])
    assert raw == a.read_bytes() and "В§9.3" in b.read_text(encoding="utf-8")
    assert (
        load_evaluation(path)[0]["manifest_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    with pytest.raises(SystemExit):
        main(["--manifest", str(path), "--output", str(path)])
    (tmp_path / "ocr.txt").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="fingerprint"):
        load_evaluation(path)


def test_manifest_paths_cannot_escape_or_overwrite_input(tmp_path):
    path = files(tmp_path)
    raw = json.loads(path.read_text())
    raw["files"][0]["path"] = "../outside.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="directory"):
        load_evaluation(path)


def test_no_customer_data_cli_and_runtime_import_isolation(tmp_path):
    output = tmp_path / "missing.json"
    main(["--output", str(output)])
    assert json.loads(output.read_text()) == unavailable_report()
    code = "import sys; import genealogy_matching.graph; import genealogy_matching.relationships; assert 'genealogy_matching.graph_evaluation' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)


def test_actual_extraction_output_cannot_be_enriched_with_gold(tmp_path):
    path = files(tmp_path)
    manifest = json.loads(path.read_text())
    people_path = tmp_path / "people.json"
    obj = json.loads(people_path.read_text(encoding="utf-8"))
    obj["datasets"][0]["limitations"] = []
    people_path.write_text(json.dumps(obj), encoding="utf-8")
    for entry in manifest["files"]:
        if entry["role"] == "people":
            entry["sha256"] = hashlib.sha256(people_path.read_bytes()).hexdigest()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="actual extraction"):
        load_evaluation(path)


def test_frozen_run_cannot_drop_or_add_automatic_proposals(tmp_path):
    path = files(tmp_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    predictions = tmp_path / "predictions.json"
    data = json.loads(predictions.read_text(encoding="utf-8"))
    source = case()[1].proposals[0].model_dump(mode="json")
    people = json.loads((tmp_path / "people.json").read_text(encoding="utf-8"))
    mentions = people["datasets"][0]["mentions"]
    source.update(subject_id=mentions[0]["id"], object_id=mentions[1]["id"])
    data["proposals"] = [source]
    predictions.write_text(json.dumps(data), encoding="utf-8")
    for entry in manifest["files"]:
        if entry["role"] == "predictions":
            entry["sha256"] = hashlib.sha256(predictions.read_bytes()).hexdigest()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="frozen C-02"):
        load_evaluation(path)


@pytest.mark.parametrize(
    "change",
    ["unapproved_reference", "unapproved_map", "49_people", "missing_sources", "stale_extraction"],
)
def test_official_acceptance_requires_each_reference_and_material_condition(change):
    people, p, ref, ids, m = case()
    if change == "unapproved_reference":
        ref = ref.model_copy(update={"approved": False})
    elif change == "unapproved_map":
        ids = ids.model_copy(update={"approved": False})
    elif change == "49_people":
        ref = ref.model_copy(update={"people": ref.people[:-1]})
    elif change == "missing_sources":
        m = m.model_copy(update={"files": tuple(f for f in m.files if f.role != "image")})
        p = p.model_copy(update={"input_sha256": m.input_sha256})
    else:
        people = people.model_copy(
            update={"datasets": (people.datasets[0].model_copy(update={"input_status": "stale"}),)}
        )
    assert assess(people, p, ref, ids, m)["official_acceptance"] == "NOT_EVALUATED"


def test_biological_and_adoption_qualifiers_are_not_interchangeable():
    people, p, ref, ids, m = case(correct=1, proposed=1)
    wrong = p.proposals[0].model_copy(
        update={"relationship": RelationshipSpec(kind="parent", parentage="biological")}
    )
    result = assess(people, p.model_copy(update={"proposals": (wrong,)}), ref, ids, m)
    assert result["relationship_errors"] == {"wrong_qualifier": 1}
    assert result["correct_automatic_relationships"] == 0


def test_truncated_run_export_and_artifact_id_reuse_rejected(tmp_path):
    from genealogy_matching.relationships import InferenceResult

    path = files(tmp_path)
    manifest = EvaluationManifest.model_validate_json(path.read_bytes())
    result = InferenceResult.model_validate_json((tmp_path / "inference.json").read_bytes())
    with pytest.raises(ValueError, match="Truncated"):
        automatic_predictions(
            manifest.dataset_id,
            (result.model_copy(update={"truncated": True, "truncation_reasons": ("limit",)}),),
            manifest,
        )
    with pytest.raises(ValueError, match="complete frozen"):
        automatic_predictions(manifest.dataset_id, (), manifest)
    entry = next(f for f in manifest.files if f.role == "ocr")
    with pytest.raises(ValueError, match="unique artifact"):
        EvaluationManifest.model_validate(
            {
                **manifest.model_dump(),
                "files": (*manifest.files, entry.model_copy(update={"path": "other.txt"})),
            }
        )
