"""Synthetic payloads produced by the real B-03 classes and BaselineExtractor."""

import copy
import hashlib
from datetime import UTC, datetime

import pytest
from genealogy_extraction import BaselineExtractor, ExtractionRequest
from genealogy_matching import (
    ConfirmedIdentity,
    HistoricalDate,
    MatchingDataset,
    NameParts,
    PersonHypothesis,
    PreparedRecord,
    ResearcherConfirmation,
    UncertainValue,
    from_artifact,
    from_extraction,
    from_structured,
    prepare_record,
)


def extracted(text="Петровъ Иванъ Ивановичъ родился около 1860; родился 1861; умер 1900–1902"):
    return BaselineExtractor().extract(
        ExtractionRequest(
            document_id="doc-1",
            page_id="page-1",
            source_id="source-1",
            input_version_id="correction-1",
            text=text,
        )
    )


def test_b03_real_models_and_roundtrip_preserve_every_assertion_and_source():
    source = extracted()
    data = from_extraction(source, extraction_version_id="extraction-1")
    assert data == from_extraction(
        source.model_dump(mode="json"), extraction_version_id="extraction-1"
    )
    assert MatchingDataset.model_validate_json(data.model_dump_json()) == data
    assert data.inputs[0].sha256 == source.text_sha256
    assert data.inputs[0].id == "correction-1" and data.inputs[0].text == source.request.text
    assert data.mentions[0].name.original == source.mentions[0].name.original
    assert data.mentions[0].parts == NameParts()
    for original, fact in zip(source.facts, data.facts, strict=True):
        assert fact.model_dump(
            mode="json", exclude={"related_mention_id", "calendar"}
        ) == original.model_dump(mode="json")
    for original, mention in zip(source.mentions, data.mentions, strict=True):
        assert mention.model_dump(
            mode="json", exclude={"input_version_ids", "parts", "alternative_names"}
        ) == original.model_dump(mode="json")
    record = data.record(data.mentions[0].id)
    assert record.birth_dates[0].precision == "approximate"
    assert len(record.birth_dates) == 2
    assert record.death_dates[0].earliest == "1900"
    assert record.death_dates[0].latest == "1902"


def test_equal_names_are_separate_mentions_no_identity_and_unknowns_stay_absent():
    data = from_extraction(extracted("Петров Иван Петрович\nПетров Иван Петрович"))
    assert len(data.mentions) == 2 and data.mentions[0].id != data.mentions[1].id
    assert all(m.person_id is None for m in data.mentions)
    assert not data.hypotheses and not data.identities
    record = data.record(data.mentions[0].id)
    assert not record.ages and not record.birth_dates and not record.document_dates
    assert UncertainValue().value is None and HistoricalDate().precision == "unknown"
    assert not record.assertions("sex")


def test_prepared_record_keeps_sources_and_serializes_without_side_effects():
    data = from_extraction(extracted())
    before = data.model_dump_json()
    prepared = prepare_record(data, data.mentions[0].id)
    assert prepared.name.key == "петров иван иванович"
    assert prepared.name.original == "Петровъ Иванъ Ивановичъ"
    assert prepared.record.facts == data.facts
    assert prepared.inputs == data.inputs and prepared.spans == data.spans
    assert PreparedRecord.model_validate_json(prepared.model_dump_json()) == prepared
    assert data.model_dump_json() == before and not data.identities
    with pytest.raises(KeyError):
        prepare_record(data, "missing")


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["inputs"][0].update(sha256="0" * 64),
        lambda d: d["mentions"][0].update(id="bad/id"),
        lambda d: d["mentions"][0].update(input_version_ids=["absent"]),
        lambda d: d["mentions"][0].update(original_text="Invented original"),
        lambda d: d["mentions"][0]["name"].update(original="Invented name"),
        lambda d: d["facts"][0].update(subject_id="absent"),
        lambda d: d["facts"][0].update(depends_on_ids=["absent"]),
        lambda d: d["facts"][0].update(contradicts_ids=["absent"]),
        lambda d: d["facts"][0]["source_refs"][0].update(document_id="other"),
        lambda d: d["spans"][0].update(end=100000),
        lambda d: d["spans"][0].update(start=1),
        lambda d: d["spans"].append(d["spans"][0]),
        lambda d: d["mentions"].append(d["mentions"][0]),
        lambda d: d["facts"][0].update(related_mention_id="absent"),
    ],
)
def test_invalid_provenance_is_rejected(change):
    payload = from_extraction(extracted()).model_dump(mode="json")
    change(payload)
    with pytest.raises(ValueError):
        MatchingDataset.model_validate(payload)


def test_cycles_contradiction_subjects_and_calendar_ranges():
    data = from_extraction(extracted()).model_dump(mode="json")
    a, b = data["facts"][:2]
    a["depends_on_ids"].append(b["id"])
    b["depends_on_ids"].append(a["id"])
    with pytest.raises(ValueError, match="Cyclic"):
        MatchingDataset.model_validate(data)
    with pytest.raises(ValueError):
        HistoricalDate(precision="range", earliest="1902", latest="1900")
    with pytest.raises(ValueError):
        HistoricalDate(precision="exact", value="1900-02-30", calendar="gregorian")
    with pytest.raises(ValueError):
        UncertainValue(precision="unknown", value="invented")
    with pytest.raises(ValueError):
        UncertainValue(precision="range", earliest="1900")


def test_full_vocabulary_and_explicit_external_researcher_decision():
    data = from_extraction(extracted()).model_dump(mode="json")
    template = copy.deepcopy(data["facts"][0])
    for i, predicate in enumerate(
        (
            "sex",
            "age",
            "birth_place",
            "residence",
            "death_place",
            "social_status",
            "estate",
            "occupation",
            "document_date",
            "father",
            "spouse",
        )
    ):
        fact = copy.deepcopy(template)
        fact.update(id=f"extra-{i}", predicate=predicate, contradicts_ids=[])
        if predicate == "father":
            fact["related_mention_id"] = data["mentions"][0]["id"]
        data["facts"].append(fact)
    validated = MatchingDataset.model_validate(data)
    record = validated.record(validated.mentions[0].id)
    assert record.assertions("sex") and record.ages and record.document_dates
    assert len(record.relatives) == 2
    mid = validated.mentions[0].id
    hypothesis = PersonHypothesis(id="hypothesis-1", mention_ids=(mid,), basis="Research question")
    assert hypothesis.status == "proposed"
    confirmation = ResearcherConfirmation(
        researcher_id="researcher-1",
        confirmed_at=datetime.now(UTC),
        basis="Externally reviewed evidence",
    )
    identity = ConfirmedIdentity(
        id="identity-1", person_id="person-1", mention_ids=(mid,), confirmation=confirmation
    )
    validated = MatchingDataset.model_validate(
        {**validated.model_dump(), "hypotheses": [hypothesis], "identities": [identity]}
    )
    assert validated.identities[0].confirmation == confirmation
    with pytest.raises(ValueError):
        ResearcherConfirmation(
            researcher_id="r", confirmed_at=datetime(1900, 1, 1), basis="No zone"
        )
    with pytest.raises(ValueError):
        ConfirmedIdentity(id="i", person_id="p", mention_ids=(mid,))


def artifact_and_structured():
    data = extracted().model_dump(mode="json")
    source = {
        "id": "source-1",
        "original_text": data["request"]["text"],
        "archive_description": {"fond": "synthetic"},
    }
    artifact = {
        "id": "extraction-1",
        "document_id": "doc-1",
        "page_id": "page-1",
        "parent_version_id": "correction-1",
        "kind": "extraction",
        "sha256": "a" * 64,
        "payload": {
            "schema_version": "1.0",
            "stage": "extraction",
            "artifact_version_id": "extraction-1",
            "document_id": "doc-1",
            "page_id": "page-1",
            "input_version_id": "correction-1",
            "source_snapshot": source,
            "data": data,
        },
    }
    structured = {
        "schema_version": "1.0",
        "document_id": "doc-1",
        "pages": [
            {
                "page_id": "page-1",
                "status": "available",
                "artifact_version_id": "extraction-1",
                "input_version_id": "correction-1",
                "source": source,
                "page": {
                    "id": "page-1",
                    "document_id": "doc-1",
                    "original_text": data["request"]["text"],
                },
                "mentions": data["mentions"],
                "facts": data["facts"],
            }
        ],
    }
    return artifact, structured


def test_a016_structured_join_preserves_version_source_and_stale_status():
    artifact, response = artifact_and_structured()
    results = from_structured(response, artifacts={artifact["id"]: artifact})
    assert len(results) == 1
    data = results[0]
    assert data.source_snapshot == response["pages"][0]["source"]
    assert data.artifact_sha256 == "a" * 64
    assert data.inputs[0].sha256 == hashlib.sha256(data.inputs[0].text.encode()).hexdigest()
    assert data.extraction_version_id == "extraction-1"
    response["pages"][0]["status"] = "stale"
    with pytest.raises(ValueError, match="Stale"):
        from_structured(response, artifacts={artifact["id"]: artifact})
    assert (
        from_structured(response, artifacts={artifact["id"]: artifact}, allow_stale=True)[
            0
        ].input_status
        == "stale"
    )
    response["pages"] = [{"page_id": "page-1", "status": "not_extracted"}]
    assert from_structured(response, artifacts={}) == ()


@pytest.mark.parametrize(
    "change",
    [
        lambda a, r: a.update(parent_version_id="wrong"),
        lambda a, r: a["payload"].update(page_id="wrong"),
        lambda a, r: a["payload"]["source_snapshot"].update(id="wrong"),
        lambda a, r: r["pages"][0].update(input_version_id="wrong"),
        lambda a, r: r["pages"][0].update(facts=[]),
        lambda a, r: r.update(document_id="wrong"),
        lambda a, r: r["pages"].append(r["pages"][0]),
    ],
)
def test_structured_mismatches_are_not_silently_accepted(change):
    artifact, response = copy.deepcopy(artifact_and_structured())
    change(artifact, response)
    with pytest.raises(ValueError):
        from_structured(response, artifacts={artifact["id"]: artifact})


def test_structured_without_input_checksum_or_artifact_is_insufficient():
    artifact, response = artifact_and_structured()
    with pytest.raises(ValueError, match="needs its extraction artifact"):
        from_structured(response, artifacts={})
    artifact["payload"]["data"]["text_sha256"] = "b" * 64
    with pytest.raises(ValueError):
        from_artifact(artifact)


def test_unknown_calendar_does_not_discard_possible_julian_leap_date():
    assert HistoricalDate(precision="exact", value="1800-02-29").calendar == "unknown"
    assert (
        HistoricalDate(precision="exact", value="1800-02-29", calendar="julian").value
        == "1800-02-29"
    )
    with pytest.raises(ValueError):
        HistoricalDate(precision="exact", value="1800-02-29", calendar="gregorian")
    with pytest.raises(ValueError):
        HistoricalDate(precision="range", earliest="1901", latest="1900", calendar="julian")


def test_alternative_name_provenance_and_unknown_page_are_supported():
    data = from_extraction(extracted()).model_dump(mode="json")
    mention = data["mentions"][0]
    mention["parts"] = {"surname": "Петровъ", "given_name": "Иванъ", "patronymic": "Ивановичъ"}
    ref = copy.deepcopy(mention["source_refs"][0])
    ref["page_id"] = None
    mention["alternative_names"] = [
        {
            "original": "Иванъ",
            "kind": "spelling",
            "basis": "Quoted variant in the source",
            "source_refs": [ref],
        }
    ]
    validated = MatchingDataset.model_validate(data)
    prepared = prepare_record(validated, mention["id"])
    assert prepared.given_name.key == "иван"
    assert prepared.record.mention.alternative_names[0].source_refs[0].page_id is None
    mention["alternative_names"][0]["source_refs"][0]["source_id"] = "absent"
    with pytest.raises(ValueError):
        MatchingDataset.model_validate(data)


def test_foreign_contradictions_and_conflicting_confirmations_are_rejected():
    data = from_extraction(
        extracted("Петров Иван Петрович родился 1860\nСидоров Иван Петрович родился 1861")
    ).model_dump(mode="json")
    data["facts"][0]["contradicts_ids"] = [data["facts"][1]["id"]]
    with pytest.raises(ValueError):
        MatchingDataset.model_validate(data)
    data["facts"][0]["contradicts_ids"] = []
    mid = data["mentions"][0]["id"]
    confirmation = {
        "researcher_id": "r",
        "confirmed_at": "2026-11-07T12:00:00+04:00",
        "basis": "Synthetic external decision",
    }
    data["identities"] = [
        {"id": "i1", "person_id": "p1", "mention_ids": [mid], "confirmation": confirmation},
        {"id": "i2", "person_id": "p2", "mention_ids": [mid], "confirmation": confirmation},
    ]
    with pytest.raises(ValueError, match="Conflicting confirmed"):
        MatchingDataset.model_validate(data)
