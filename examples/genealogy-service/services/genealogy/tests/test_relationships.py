"""Synthetic fixtures over real B-03/C-01 types; no archival accuracy claim."""

import copy
import hashlib
from datetime import UTC, datetime

import pytest
from genealogy_extraction import BaselineExtractor, ExtractionRequest
from genealogy_matching import (
    ConfirmedIdentity,
    Fact,
    MatchingDataset,
    PersonHypothesis,
    ResearcherConfirmation,
)
from genealogy_matching.relationships import (
    Participant,
    ProvenanceRef,
    RelationshipProposal,
    RelationshipResult,
    RelationshipSpec,
    build_context,
    context_from_artifact,
    context_from_extraction,
    extract_direct_evidence,
    refresh_current,
    verify_provenance,
)
from pydantic import ValidationError

A = "Иванов Иван Иванович"
B = "Петров Петр Петрович"
C = "Сидоров Павел Павлович"
D = "Орлова Анна Ивановна"


def extraction(text):
    return BaselineExtractor().extract(
        ExtractionRequest(
            document_id="doc",
            page_id="page",
            source_id="source",
            input_version_id="correction-1",
            text=text,
        )
    )


def context(text, **kwargs):
    return context_from_extraction(extraction(text), extraction_version_id="extraction-1", **kwargs)


def analyze(text, **kwargs):
    ctx = context(text, **kwargs)
    return ctx, extract_direct_evidence(ctx)


@pytest.mark.parametrize(
    ("role", "kind", "parent_first"),
    [
        ("сын", "parent", False),
        ("дочь", "parent", False),
        ("сын крестьянина", "parent", False),
        ("дочь крестьянина", "parent", False),
        ("отец", "parent", True),
        ("мать", "parent", True),
        ("муж", "spouse", None),
        ("жена", "spouse", None),
        ("супруг", "spouse", None),
        ("супруга", "spouse", None),
        ("брат", "sibling", None),
        ("сестра", "sibling", None),
        ("родной брат", "sibling", None),
        ("родная сестра", "sibling", None),
        ("усыновлённый", "adoptive_parent", False),
        ("удочерённая", "adoptive_parent", False),
        ("усыновлённый сын", "adoptive_parent", False),
        ("удочерённая дочь", "adoptive_parent", False),
        ("приёмный сын", "adoptive_parent", False),
        ("приёмная дочь", "adoptive_parent", False),
    ],
)
def test_explicit_relationships_and_direction(role, kind, parent_first):
    ctx, result = analyze(f"{A} — {role} {B}.")
    assert len(result.proposals) == 1
    proposal = result.proposals[0]
    assert proposal.relationship.kind == kind
    mids = [m.id for m in ctx.dataset.mentions]
    if parent_first is not None:
        assert proposal.subject.mention_id == mids[0 if parent_first else 1]
        assert proposal.object.mention_id == mids[1 if parent_first else 0]
        assert proposal.view().role == kind
        assert proposal.view(reverse=True).role == (
            "child" if kind == "parent" else "adoptive_child"
        )
    else:
        assert proposal.direction == "symmetric"
        assert proposal.subject.key < proposal.object.key
    assert proposal.status == "proposed"
    assert proposal.origin == "automatic"
    assert 0 <= proposal.confidence_percent <= 100
    assert verify_provenance(result.evidence[0], ctx)


@pytest.mark.parametrize(
    "text",
    [
        f"{A}: родители {B} и {C}.",
        f"Родители {A}: {B} и {C}.",
        f"У {B} и {C} родился сын {A}.",
    ],
)
def test_two_explicit_parents_only(text):
    ctx, result = analyze(text)
    assert len(result.proposals) == 2
    child_id = next(m.id for m in ctx.dataset.mentions if m.original_text == A)
    assert {p.object.mention_id for p in result.proposals} == {child_id}
    assert all(p.relationship.parentage == "unknown" for p in result.proposals)


def test_single_parent_does_not_create_a_second_one():
    _, result = analyze(f"У {B} родился сын {A}.")
    assert len(result.proposals) == 1
    assert result.proposals[0].relationship.parentage == "unknown"


@pytest.mark.parametrize("verb", ["венчались", "вступили в брак"])
def test_marriage_event_and_date(verb):
    _, result = analyze(f"{A} и {B} {verb} в 1891 году.")
    proposal = result.proposals[0]
    assert proposal.relationship.marital_status == "historical"
    assert proposal.relationship.date.value == "1891"
    assert proposal.relationship.event_id


@pytest.mark.parametrize(
    ("term", "status"),
    [
        ("вдовец", "former"),
        ("вдова", "former"),
        ("бывшая жена", "former"),
        ("бывший муж", "former"),
        ("нынешняя жена", "current"),
        ("жена", "historical"),
    ],
)
def test_marital_status_is_not_a_single_exclusive_marriage(term, status):
    _, result = analyze(f"{A} — {term} {B}.")
    assert len(result.proposals) == 1
    assert result.proposals[0].relationship.marital_status == status


def test_foster_term_does_not_assert_legal_adoption_or_biology():
    _, result = analyze(f"{A} — приёмный сын {B}.")
    p = result.proposals[0]
    assert p.relationship.kind == "adoptive_parent"
    assert p.relationship.adoption_basis == "foster_term"
    assert p.relationship.parentage == "unknown"
    assert p.negatives and p.confidence_percent == 60
    assert result.evidence[0].uncertain
    assert "юридическое" in " ".join(result.evidence[0].explanations).lower()


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (f"{A} не являлся сыном {B}.", "negation"),
        (f"{A} — не сын {B}.", "negation"),
        (f"«{A} — сын {B}».", "reported_claim"),
        (f"По словам писаря {A} — сын {B}.", "reported_claim"),
        (f"{A}: его отец {B}.", "unresolved_pronoun"),
        (f"{A} — сын [неразборчиво] {B}.", "illegible_text"),
        (f"{A} — крестный отец {B}.", "non_kin_role"),
        (f"{A} — cын {B}.", "ocr_cue"),
        (f"{A} — жепа {B}.", "ocr_cue"),
    ],
)
def test_unsafe_cues_remain_unresolved(text, reason):
    _, result = analyze(text)
    assert not result.proposals
    assert result.unresolved
    assert reason in result.unresolved[0].unresolved_reasons
    assert result.unresolved[0].source_refs[0].quote in text


@pytest.mark.parametrize(
    "text",
    [
        f"{A} — сын неизвестного.",
        f"{A} — вдовец.",
        f"{A}: её брат.",
        f"{A} — сын Петра.",
    ],
)
def test_missing_endpoint_never_creates_a_person(text):
    _, result = analyze(text)
    assert not result.proposals and result.unresolved
    assert result.unresolved[0].object.kind == "unresolved"
    assert result.unresolved[0].object.person_id is None


@pytest.mark.parametrize(
    "text",
    [
        f"{A} и {B} в одном домохозяйстве.",
        f"{A} — опекун {B}.",
        f"{A} — воспитанник {B}.",
        f"{A} и {B}: поручители.",
        f"{A} и {B}: восприемники.",
    ],
)
def test_household_and_social_roles_do_not_create_kinship(text):
    _, result = analyze(text)
    assert not result.proposals


def test_unknown_sentence_structure_retains_cues_without_relationships():
    _, result = analyze(f"{A} — сын {B}.", text_structure="unknown")
    assert not result.proposals
    assert "unknown_structure" in result.unresolved[0].unresolved_reasons


def test_multiple_families_use_local_boundaries():
    text = f"{A} — сын {B}; {C} — отец {D}."
    ctx, result = analyze(text)
    assert len(result.proposals) == 2
    lookup = {m.original_text: m.id for m in ctx.dataset.mentions}
    assert {(p.subject.mention_id, p.object.mention_id) for p in result.proposals} == {
        (lookup[B], lookup[A]),
        (lookup[C], lookup[D]),
    }


def test_multiple_families_without_a_safe_boundary_are_not_joined():
    _, result = analyze(f"{A} — сын {B}, {C} — отец {D}.")
    assert not result.proposals and result.unresolved


def test_equal_names_are_distinct_occurrences_not_identity():
    ctx, result = analyze(f"{A} — сын {B}; {A} — сын {C}.")
    sons = [m.id for m in ctx.dataset.mentions if m.original_text == A]
    assert len(sons) == 2 and sons[0] != sons[1]
    assert len(result.proposals) == 2
    assert {p.object.mention_id for p in result.proposals} == set(sons)
    assert all(p.object.person_id is None for p in result.proposals)


def test_duplicate_names_without_spans_do_not_guess_occurrence_positions():
    ctx = context(f"{A} — сын {B}; {A} — сын {C}.")
    data = ctx.dataset.model_dump()
    data["spans"] = []
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert not result.proposals
    assert any("unlocated_mention" in e.unresolved_reasons for e in result.unresolved)


def test_unique_literal_fallback_without_span_and_no_invented_boundaries():
    ctx = context(f"{A} — сын {B}.")
    data = ctx.dataset.model_dump()
    data["spans"] = []
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert len(result.proposals) == 1


def test_prereform_preserves_exact_original_and_unicode_character_offsets():
    text = "Петровъ Иванъ Ивановичъ — сынъ Сидоровъ Петръ Петровичъ."
    ctx, result = analyze(text)
    assert len(result.proposals) == 1
    evidence = result.evidence[0]
    ref = evidence.source_refs[0]
    assert ref.quote == text
    assert ref.quote == ctx.dataset.inputs[0].text[ref.start : ref.end]
    assert evidence.original_term == "сынъ"
    assert ref.text_sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()


def fact_context(text, predicates, *, reverse=False, quote=None):
    # Typed-source fixtures must state kinship; a bare predicate over names is not
    # direct evidence from historical text. Negative tests supply an explicit quote.
    from genealogy_matching.relationships.rules import cue_matches

    if quote is None and not next(cue_matches(text), None):
        terms = {
            "parent": "родитель",
            "father": "отец",
            "mother": "мать",
            "child": "ребенок",
            "biological_parent": "родитель",
            "biological_child": "ребенок",
            "adoptive_parent": "усыновленный",
            "adoptive_child": "усыновленный",
            "spouse": "супруг",
            "sibling": "брат",
            "brother": "брат",
            "sister": "сестра",
        }
        text = text.rstrip(".") + " / " + ", ".join(terms[p] for p in predicates) + "."
    ctx = context(text)
    data = ctx.dataset.model_dump()
    a, b = data["mentions"][:2]
    source = dict(a["source_refs"][0], quote=text if quote is None else quote)
    data["facts"] = [
        Fact(
            id=f"relation-fact-{i}",
            subject_id=b["id"] if reverse and i % 2 else a["id"],
            related_mention_id=a["id"] if reverse and i % 2 else b["id"],
            predicate=predicate,
            value={"value": None, "precision": "unknown"},
            source_refs=(source,),
            basis="Explicit structured assertion",
            depends_on_ids=(a["id"], b["id"], "correction-1"),
        ).model_dump()
        for i, predicate in enumerate(predicates)
    ]
    return build_context(MatchingDataset.model_validate(data))


@pytest.mark.parametrize(
    ("pred", "kind", "inverse"),
    [
        ("father", "parent", True),
        ("mother", "parent", True),
        ("parent", "parent", True),
        ("child", "parent", False),
        ("adoptive_parent", "adoptive_parent", True),
        ("adoptive_child", "adoptive_parent", False),
        ("biological_parent", "parent", True),
        ("biological_child", "parent", False),
        ("spouse", "spouse", None),
        ("brother", "sibling", None),
        ("sister", "sibling", None),
        ("sibling", "sibling", None),
    ],
)
def test_real_c01_structured_relation_predicates(pred, kind, inverse):
    ctx = fact_context(f"{A} / {B}.", [pred])
    result = extract_direct_evidence(ctx)
    assert len(result.proposals) == 1
    p = result.proposals[0]
    assert p.relationship.kind == kind
    if inverse is not None:
        assert p.subject.mention_id == ctx.dataset.mentions[int(inverse)].id
    assert p.relationship.parentage == (
        "biological" if pred.startswith("biological_") else "unknown"
    )
    assert result.evidence[0].source_refs[0].fact_ids == ("relation-fact-0",)


@pytest.mark.parametrize("predicate", ["spouse", "sibling"])
def test_symmetric_reverse_assertions_and_repeated_support_do_not_duplicate(predicate):
    ctx = fact_context(f"{A} / {B}.", [predicate] * 3, reverse=True)
    result = extract_direct_evidence(ctx)
    assert len(result.evidence) == 3
    assert len(result.proposals) == 1
    assert len(result.proposals[0].evidence_ids) == 3
    assert result.proposals[0].confidence_percent == 85


def test_separate_marriage_events_between_same_endpoints_are_preserved():
    text = f"{A} / {B}. Венчались в 1880 году; Вступили в брак в 1890 году."
    ctx = fact_context(text, ["spouse", "spouse"])
    data = ctx.dataset.model_dump()
    for i, quote in enumerate(["Венчались в 1880 году", "Вступили в брак в 1890 году"]):
        data["facts"][i]["source_refs"][0]["quote"] = quote
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert len(result.proposals) == 2
    assert len({p.relationship.event_id for p in result.proposals}) == 2
    assert len({(p.subject.key, p.object.key) for p in result.proposals}) == 1


def test_structured_relation_with_unresolved_relative_keeps_fact_and_quote():
    ctx = fact_context(f"{A} / {B}.", ["father"])
    data = ctx.dataset.model_dump()
    data["facts"][0]["related_mention_id"] = None
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert not result.proposals and result.unresolved
    assert result.unresolved[0].source_refs[0].fact_ids == ("relation-fact-0",)


def test_absent_quote_is_null_and_never_fabricated():
    ctx = fact_context(f"{A} / {B}.", ["father"], quote="")
    result = extract_direct_evidence(ctx)
    assert not result.proposals
    assert result.unresolved[0].source_refs[0].quote is None
    assert result.unresolved[0].source_refs[0].start is None
    assert "missing_quote" in result.unresolved[0].unresolved_reasons
    assert verify_provenance(result.unresolved[0], ctx)


def test_structured_fact_cannot_hide_negation_with_a_small_quote():
    text = f"{A} не являлся сыном {B}."
    ctx = fact_context(text, ["father"], quote="сыном")
    result = extract_direct_evidence(ctx)
    assert not result.proposals
    assert all(e.negated for e in result.evidence)


def test_structured_contradictions_are_retained_as_negative_reasons():
    ctx = fact_context(f"{A} / {B}.", ["father", "father"])
    data = ctx.dataset.model_dump()
    data["facts"][0]["contradicts_ids"] = ["relation-fact-1"]
    data["facts"][1]["contradicts_ids"] = ["relation-fact-0"]
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert len(result.proposals) == 1
    assert result.proposals[0].negatives
    assert all(e.contradictory for e in result.evidence)


def test_sex_is_explicit_context_not_a_deduction_from_names():
    ctx, result = analyze(f"{A} — сестра {B}.")
    p = result.proposals[0]
    view = p.view(reverse=p.subject.mention_id != ctx.dataset.mentions[0].id)
    assert view.role == "sister"
    assert p.view(reverse=p.subject.mention_id == ctx.dataset.mentions[0].id).role == "sibling"


def test_linked_person_and_matching_hypothesis_do_not_confirm_identity():
    ctx = context(f"{A} — сын {B}.")
    data = ctx.dataset.model_dump()
    data["mentions"][0]["person_id"] = "person-linked-only"
    data["hypotheses"] = [
        PersonHypothesis(
            id="match-hypothesis",
            mention_ids=tuple(m.id for m in ctx.dataset.mentions),
            basis="Same names / high C-01 score",
        ).model_dump()
    ]
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert all(
        p.kind == "mention" and p.person_id is None
        for e in result.evidence
        for p in (e.subject, e.object)
    )


def test_external_confirmed_group_is_referenced_without_physical_merge():
    ctx = context(f"{A} — сын {B}.")
    data = ctx.dataset.model_dump()
    data["identities"] = [
        ConfirmedIdentity(
            id="confirmed-identity",
            person_id="person-1",
            mention_ids=(ctx.dataset.mentions[0].id,),
            confirmation=ResearcherConfirmation(
                researcher_id="researcher",
                confirmed_at=datetime(2026, 11, 10, tzinfo=UTC),
                basis="Externally supplied researcher decision",
            ),
        ).model_dump()
    ]
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    child = result.proposals[0].object
    assert child.kind == "confirmed_identity"
    assert child.mention_id == ctx.dataset.mentions[0].id
    assert child.person_id == "person-1"


def test_same_confirmed_identity_cannot_generate_self_relationship():
    ctx = context(f"{A} — сын {B}.")
    data = ctx.dataset.model_dump()
    data["identities"] = [
        ConfirmedIdentity(
            id="identity",
            person_id="person",
            mention_ids=tuple(m.id for m in ctx.dataset.mentions),
            confirmation=ResearcherConfirmation(
                researcher_id="researcher",
                confirmed_at=datetime(2026, 11, 10, tzinfo=UTC),
                basis="External decision",
            ),
        ).model_dump()
    ]
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert not result.proposals
    assert "same_identity" in result.unresolved[0].unresolved_reasons


def artifact(text):
    extracted = extraction(text)
    return {
        "id": "extraction-1",
        "kind": "extraction",
        "sha256": "a" * 64,
        "document_id": "doc",
        "page_id": "page",
        "parent_version_id": "correction-1",
        "payload": {
            "schema_version": "1.0",
            "stage": "extraction",
            "artifact_version_id": "extraction-1",
            "document_id": "doc",
            "page_id": "page",
            "input_version_id": "correction-1",
            "data": extracted.model_dump(mode="json"),
            "source_snapshot": {
                "id": "source",
                "kind": "archive",
                "title": "Synthetic metric book",
                "url": None,
                "original_text": text,
                "archive_description": {
                    "repository": "Test archive",
                    "fond": "1",
                    "inventory": "2",
                    "file": "3",
                    "sheets": "4",
                    "description": None,
                },
            },
        },
    }


def test_artifact_adapter_preserves_source_versions_digests_and_archive_metadata():
    ctx = context_from_artifact(artifact(f"{A} — сын {B}."))
    result = extract_direct_evidence(ctx)
    ref = result.evidence[0].source_refs[0]
    assert ref.extraction_version_id == "extraction-1"
    assert ref.input_version_id == "correction-1"
    assert ref.artifact_sha256 == "a" * 64
    assert ref.archive_description["fond"] == "1"
    assert ref.source_snapshot_sha256
    assert (ref.source_id, ref.document_id, ref.page_id) == ("source", "doc", "page")
    assert verify_provenance(result.evidence[0], ctx)


def test_artifact_wrong_input_or_text_digest_is_rejected():
    dto = artifact(f"{A} — сын {B}.")
    dto["parent_version_id"] = "another-version"
    with pytest.raises(ValueError):
        context_from_artifact(dto)
    dto = artifact(f"{A} — сын {B}.")
    dto["payload"]["data"]["text_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        context_from_artifact(dto)


@pytest.mark.parametrize(
    "field",
    [
        "quote",
        "start",
        "text_sha256",
        "document_id",
        "artifact_sha256",
        "extraction_version_id",
        "source_id",
        "page_id",
        "input_version_id",
        "mention_ids",
    ],
)
def test_provenance_verification_rejects_tampering(field):
    ctx = context_from_artifact(artifact(f"{A} — сын {B}."))
    result = extract_direct_evidence(ctx)
    data = result.evidence[0].model_dump()
    ref = data["source_refs"][0]
    ref[field] = {
        "quote": "Вымышленная цитата",
        "start": 1,
        "text_sha256": "b" * 64,
        "document_id": "wrong-doc",
        "artifact_sha256": "b" * 64,
        "extraction_version_id": "wrong-extraction",
        "source_id": "wrong-source",
        "page_id": "wrong-page",
        "input_version_id": "wrong-input",
        "mention_ids": ["invented-mention"],
    }[field]
    changed = type(result.evidence[0]).model_validate(data)
    with pytest.raises(ValueError):
        verify_provenance(changed, ctx)


def test_stale_input_and_changed_source_never_reset_review_decision():
    ctx = context_from_artifact(artifact(f"{A} — сын {B}."))
    p = extract_direct_evidence(ctx).proposals[0]
    decided = RelationshipProposal.model_validate({**p.model_dump(), "status": "rejected"})
    dto = artifact(f"{A} — сын {B}.")
    dto["payload"]["source_snapshot"]["archive_description"]["fond"] = "another-fond"
    changed = context_from_artifact(dto)
    refreshed = refresh_current(decided, changed)
    assert not refreshed.current and refreshed.status == "rejected"
    assert refreshed.source_refs == decided.source_refs
    assert refresh_current(decided, ctx).current
    stale = context_from_artifact(artifact(f"{A} — сын {B}."), status="stale")
    assert not refresh_current(decided, stale).current
    assert not extract_direct_evidence(stale).proposals[0].current


def test_changed_text_extraction_or_fact_revision_invalidates_old_basis():
    ctx = fact_context(f"{A} / {B}.", ["father"])
    p = extract_direct_evidence(ctx).proposals[0]
    for change in ("extraction", "fact", "text"):
        data = ctx.dataset.model_dump()
        if change == "extraction":
            data["extraction_version_id"] = "extraction-2"
        elif change == "fact":
            data["facts"][0]["revision"] += 1
        else:
            data["inputs"][0]["text"] += " Новая строка."
            data["inputs"][0]["sha256"] = hashlib.sha256(
                data["inputs"][0]["text"].encode()
            ).hexdigest()
        assert not refresh_current(p, build_context(MatchingDataset.model_validate(data))).current


def test_result_roundtrip_repeatability_and_input_order_independence():
    ctx = fact_context(f"{A} — сын {B}.", ["father"])
    before = ctx.model_dump_json()
    first = extract_direct_evidence(ctx)
    assert RelationshipResult.model_validate_json(first.model_dump_json()) == first
    assert extract_direct_evidence(ctx).model_dump_json() == first.model_dump_json()
    data = ctx.dataset.model_dump()
    for key in ("mentions", "facts", "spans"):
        data[key] = tuple(reversed(data[key]))
    reordered = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert reordered == first
    assert ctx.model_dump_json() == before


@pytest.mark.parametrize("bad", [-1, 101, float("nan"), float("inf")])
def test_confidence_range_is_enforced(bad):
    _, result = analyze(f"{A} — сын {B}.")
    with pytest.raises(ValidationError):
        RelationshipProposal.model_validate(
            {
                **result.proposals[0].model_dump(),
                "confidence_percent": bad,
            }
        )


def test_model_contracts_reject_conflation_and_partial_coordinates():
    with pytest.raises(ValueError):
        Participant(kind="mention", mention_id="m", person_id="invented")
    with pytest.raises(ValueError):
        Participant(kind="unresolved", person_id="invented", unresolved_reason="unknown")
    with pytest.raises(ValueError):
        RelationshipSpec(kind="adoptive_parent", parentage="biological")
    with pytest.raises(ValueError):
        RelationshipSpec(kind="sibling", marital_status="current")
    with pytest.raises(ValueError):
        ProvenanceRef(
            source_id="s",
            document_id="d",
            page_id="p",
            input_version_id="v",
            text_sha256="a" * 64,
            start=0,
            quote="quote",
        )
    _, result = analyze(f"{A} — брат {B}.")
    p = result.proposals[0]
    with pytest.raises(ValueError):
        RelationshipProposal.model_validate(
            {
                **p.model_dump(),
                "subject": p.object.model_dump(),
                "object": p.subject.model_dump(),
            }
        )


def test_context_copies_mutable_source_snapshot_and_revalidates_unsafe_model_copy():
    dto = artifact(f"{A} — сын {B}.")
    ctx = context_from_artifact(dto)
    initial = copy.deepcopy(ctx.dataset.source_snapshot)
    dto["payload"]["source_snapshot"]["archive_description"]["fond"] = "tamper"
    assert ctx.dataset.source_snapshot == initial
    bad_input = ctx.dataset.inputs[0].model_copy(update={"text": "modified"})
    bad_data = ctx.dataset.model_copy(update={"inputs": (bad_input,)})
    with pytest.raises(ValueError):
        build_context(bad_data)


def test_input_markers_are_not_interpreted_as_occurrences():
    _, result = analyze("@0@ — сын @1@.")
    assert not result.proposals and result.unresolved
    assert "syntax_collision" in result.unresolved[0].unresolved_reasons


def test_unknown_name_with_real_mention_id_is_an_unresolved_participant():
    ctx = context(f"{A} — сын {B}.")
    data = ctx.dataset.model_dump()
    data["mentions"][0]["name"] = {"value": None, "precision": "unknown"}
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert not result.proposals and result.unresolved
    evidence = result.unresolved[0]
    assert evidence.object.kind == "unresolved"
    assert evidence.object.mention_id == ctx.dataset.mentions[0].id


@pytest.mark.parametrize("quote_open", ["«", '"', "“", "„"])
def test_quote_context_crossing_sentence_boundaries_is_not_lost(quote_open):
    _, result = analyze(f"{quote_open}Показание писаря. {A} — сын {B}. Конец цитаты")
    assert not result.proposals and result.unresolved
    assert "reported_claim" in result.unresolved[0].unresolved_reasons


def test_evidence_replay_rejects_fact_revision_change():
    ctx = fact_context(f"{A} / {B}.", ["father"])
    evidence = extract_direct_evidence(ctx).evidence[0]
    data = ctx.dataset.model_dump()
    data["facts"][0]["revision"] += 1
    with pytest.raises(ValueError):
        verify_provenance(evidence, build_context(MatchingDataset.model_validate(data)))


def test_repeated_ambiguous_fact_quote_without_coordinates_stays_unresolved():
    text = f"{A} / {B}; отец; отец."
    ctx = fact_context(text, ["father"], quote="отец")
    result = extract_direct_evidence(ctx)
    assert not result.proposals
    assert any("ambiguous_quote" in e.unresolved_reasons for e in result.unresolved)


def test_overlapping_confirmation_groups_have_deterministic_identity_reference():
    ctx = context(f"{A} — сын {B}.")
    data = ctx.dataset.model_dump()
    first = ConfirmedIdentity(
        id="identity-1",
        person_id="person-1",
        mention_ids=(ctx.dataset.mentions[0].id,),
        confirmation=ResearcherConfirmation(
            researcher_id="r", confirmed_at=datetime(2026, 11, 10, tzinfo=UTC), basis="External"
        ),
    ).model_dump()
    second = {**first, "id": "identity-2"}
    data["identities"] = [first, second]
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    data["identities"].reverse()
    assert result == extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))


def test_result_rejects_forged_source_or_unresolved_list():
    _, result = analyze(f"{A} — сын {B}.")
    data = result.model_dump()
    data["unresolved"] = data["evidence"]
    with pytest.raises(ValueError):
        RelationshipResult.model_validate(data)
    data = result.model_dump()
    data["proposals"][0]["source_refs"][0]["document_id"] = "forged"
    with pytest.raises(ValueError):
        RelationshipResult.model_validate(data)


@pytest.mark.parametrize("verb", ["усыновил", "усыновила", "удочерил", "удочерила"])
def test_explicit_adoption_verbs(verb):
    ctx, result = analyze(f"{A} {verb} {B}.")
    assert len(result.proposals) == 1
    proposal = result.proposals[0]
    assert proposal.subject.mention_id == ctx.dataset.mentions[0].id
    assert proposal.relationship.adoption_basis == "explicit_adoption"


@pytest.mark.parametrize("verb", ["венчались", "вступили в брак"])
def test_wedding_before_two_explicit_mentions(verb):
    _, result = analyze(f"{verb.capitalize()} {A} и {B} в 1891 году.")
    assert len(result.proposals) == 1
    assert result.proposals[0].relationship.date.value == "1891"


def test_text_and_structured_evidence_for_same_wedding_do_not_duplicate_event():
    ctx = fact_context(f"{A} и {B} венчались в 1891 году.", ["spouse"])
    result = extract_direct_evidence(ctx)
    assert len(result.evidence) == 2
    assert len(result.proposals) == 1
    assert result.proposals[0].relationship.date.value == "1891"
    assert len(result.proposals[0].evidence_ids) == 2


@pytest.mark.parametrize("status", ["proposed", "confirmed", "rejected"])
def test_review_states_are_typed_contracts_only(status):
    _, result = analyze(f"{A} — сын {B}.")
    proposal = RelationshipProposal.model_validate(
        {
            **result.proposals[0].model_dump(),
            "status": status,
            "origin": "manual",
        }
    )
    assert proposal.status == status and proposal.origin == "manual"
    assert extract_direct_evidence(context(f"{A} — сын {B}.")).proposals[0].status == "proposed"


def test_small_fact_quote_and_text_share_the_same_verified_marriage_event():
    ctx = fact_context(f"{A} и {B} венчались в 1891 году.", ["spouse"], quote="венчались")
    result = extract_direct_evidence(ctx)
    assert len(result.proposals) == 1
    assert len(result.proposals[0].evidence_ids) == 2
    assert result.proposals[0].relationship.date.value == "1891"


def test_ambiguous_adoption_cue_keeps_adoption_kind():
    _, result = analyze(f"По словам писаря {A} усыновил {B}.")
    assert not result.proposals and result.unresolved
    assert result.unresolved[0].relationship.kind == "adoptive_parent"


def test_two_marriage_events_within_complex_sentence_are_not_collapsed():
    text = f"{A} / {B}. Венчались в 1880 году, затем вступили в брак в 1890 году."
    ctx = fact_context(text, ["spouse", "spouse"])
    data = ctx.dataset.model_dump()
    for i, quote in enumerate(["Венчались в 1880 году", "вступили в брак в 1890 году"]):
        data["facts"][i]["source_refs"][0]["quote"] = quote
    result = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert len(result.proposals) == 2


def test_unresolved_roles_preserve_occurrence_ids_without_assigning_endpoints():
    ctx, result = analyze(f"{A}: его отец {B}.")
    evidence = result.unresolved[0]
    assert evidence.subject.kind == evidence.object.kind == "unresolved"
    assert set(evidence.source_refs[0].mention_ids) == {m.id for m in ctx.dataset.mentions}
    assert verify_provenance(evidence, ctx)


def test_invalid_ocr_marriage_year_is_unresolved_instead_of_crashing():
    _, result = analyze(f"{A} и {B} венчались в 0000 году.")
    assert not result.proposals and result.unresolved
