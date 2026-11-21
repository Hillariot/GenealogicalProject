"""Synthetic adversarial families. These tests do not measure archival precision."""

import copy
import hashlib
from datetime import UTC, datetime

import genealogy_matching.relationships.inference as inference
import pytest
from genealogy_matching.models import (
    ConfirmedIdentity,
    Fact,
    MatchingDataset,
    Mention,
    NameParts,
    PersonHypothesis,
    ResearcherConfirmation,
    SourceRef,
    TextVersion,
    UncertainValue,
)
from genealogy_matching.relationships import (
    ConfirmedKinship,
    InferenceConfig,
    InferenceResult,
    RelationshipContext,
    RelationshipSpec,
    build_context,
    extract_direct_evidence,
    infer_relationships,
    refresh_current,
    validate_family,
    verify_inference_provenance,
)
from genealogy_matching.relationships.engine import _ref
from genealogy_matching.relationships.models import digest
from pydantic import ValidationError


def fixture(rows=(), names=None):
    names = names or {
        "p": "Иванов Иван Петрович",
        "a": "Иванов Павел Иванович",
        "b": "Иванова Анна Ивановна",
    }
    source_roles = {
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
    lines = [
        *names.values(),
        *(
            f"record-{i}: {source_roles.get(predicate, '')} {value if not isinstance(value, dict) else ' '.join(str(v) for v in value.values())}"
            for i, (_, predicate, value, *_) in enumerate(rows)
        ),
    ]
    text = ".\n".join(lines)
    version = TextVersion(
        id="v",
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_id="source",
        document_id="doc",
        page_id="page",
    )
    mentions = tuple(
        Mention(
            id=mid,
            name=UncertainValue(value=name, original=name, precision="exact"),
            original_text=name,
            parts=NameParts(
                given_name=name.split()[1], patronymic=name.split()[2], surname=name.split()[0]
            ),
            input_version_ids=("v",),
            source_refs=(
                SourceRef(source_id="source", document_id="doc", page_id="page", quote=text),
            ),
        )
        for mid, name in names.items()
    )
    facts = []
    for i, (subject, predicate, value, *related) in enumerate(rows):
        facts.append(
            Fact(
                id=f"f{i}",
                subject_id=subject,
                predicate=predicate,
                value=UncertainValue(**value)
                if isinstance(value, dict)
                else UncertainValue(value=value, precision="exact"),
                related_mention_id=related[0] if related else None,
                source_refs=(
                    SourceRef(
                        source_id="source",
                        document_id="doc",
                        page_id="page",
                        quote=lines[len(names) + i],
                    ),
                ),
                depends_on_ids=(subject, "v"),
                basis="synthetic source assertion",
            )
        )
    return build_context(MatchingDataset(inputs=(version,), mentions=mentions, facts=tuple(facts)))


def reviewed(ctx, edges, biological=False):
    links = []
    for i, (parent, child, *kind) in enumerate(edges):
        relation = kind[0] if kind else "parent"
        spec = RelationshipSpec(
            kind=relation,
            parentage="biological" if biological and relation == "parent" else "unknown",
            adoption_basis="explicit_adoption" if relation == "adoptive_parent" else "unspecified",
        )
        links.append(
            ConfirmedKinship(
                id=f"review{i}",
                subject_id=parent,
                object_id=child,
                relationship=spec,
                source_refs=(
                    _ref(
                        ctx.dataset,
                        ctx.dataset.inputs[0],
                        quote=ctx.dataset.inputs[0].text,
                        start=0,
                        end=len(ctx.dataset.inputs[0].text),
                        mentions=(parent, child),
                    ),
                ),
                confirmation=ResearcherConfirmation(
                    researcher_id="researcher",
                    confirmed_at=datetime(2020, 1, 1, tzinfo=UTC),
                    basis="synthetic review",
                ),
            )
        )
    return build_context(ctx.dataset, confirmed_links=tuple(links))


def kinds(result, kind):
    return [p for p in result.proposals if p.relationship.kind == kind]


def codes(proposal):
    return {f.code for f in proposal.factors}


def test_indirect_parent_requires_explicit_kinship_dates_and_patronymic():
    ctx = fixture(
        (("p", "relative", "kin", "a"), ("p", "birth_date", "1850"), ("a", "birth_date", "1880"))
    )
    before = copy.deepcopy(ctx.model_dump())
    result = infer_relationships(ctx)
    assert len(result.proposals) == 1
    p = result.proposals[0]
    assert (p.subject.key, p.object.key, p.relationship.parentage) == ("p", "a", "unknown")
    assert {
        "PATRONYMIC_COMPATIBILITY",
        "TEMPORAL_COMPATIBILITY",
        "UNCONFIRMED_DEPENDENCY",
    } <= codes(p)
    assert p.dependency_ids == ("f0", "f1", "f2")
    assert p.evidence_types == ("indirect",)
    assert p.is_low_confidence and not p.is_publishable
    assert ctx.model_dump() == before
    assert InferenceResult.model_validate_json(result.model_dump_json()) == result
    assert verify_inference_provenance(result.evidence[0], ctx)
    assert all(f.description and f.source_refs for f in p.factors)


@pytest.mark.parametrize(
    "predicate", ["household", "family_record", "residence", "social_status", "place"]
)
def test_weak_context_never_generates_kinship(predicate):
    ctx = fixture(
        (
            ("p", predicate, "same"),
            ("a", predicate, "same"),
            ("p", "birth_date", "1850"),
            ("a", "birth_date", "1880"),
        )
    )
    assert not infer_relationships(ctx).proposals


@pytest.mark.parametrize("missing", ["birth", "patronymic", "anchor"])
def test_insufficient_combinations_abstain(missing):
    rows = [("p", "relative", "kin", "a"), ("p", "birth_date", "1850"), ("a", "birth_date", "1880")]
    if missing == "anchor":
        rows.pop(0)
    if missing == "birth":
        rows.pop()
    ctx = fixture(rows)
    if missing == "patronymic":
        data = ctx.dataset.model_dump()
        data["mentions"][1]["parts"]["patronymic"] = None
        ctx = build_context(MatchingDataset.model_validate(data))
    assert not infer_relationships(ctx).proposals


@pytest.mark.parametrize(
    ("parent", "child", "code"),
    [
        ("1850", "1880", "TEMPORAL_COMPATIBILITY"),
        ("1880", "1850", "TEMPORAL_CONFLICT"),
        ({"value": "1870", "precision": "approximate"}, "1880", "TEMPORAL_COMPATIBILITY"),
        (
            {"precision": "range", "earliest": "1860", "latest": "1870"},
            "1880",
            "TEMPORAL_COMPATIBILITY",
        ),
    ],
)
def test_dates_are_intervals_and_conflicts_are_retained(parent, child, code):
    ctx = fixture(
        (("a", "parent", "parent", "p"), ("p", "birth_date", parent), ("a", "birth_date", child))
    )
    result = infer_relationships(ctx)
    assert len(result.proposals) == 1 and code in codes(result.proposals[0])
    assert result.proposals[0].status == "proposed"


def test_age_uses_document_date_and_alternatives_are_preserved():
    ctx = fixture(
        (
            ("a", "parent", "parent", "p"),
            ("p", "age", "50"),
            ("p", "document_date", "1900"),
            ("a", "age", "20"),
            ("a", "document_date", "1900"),
        )
    )
    p = infer_relationships(ctx).proposals[0]
    assert "TEMPORAL_COMPATIBILITY" in codes(p)
    factor = next(f for f in p.factors if f.code == "TEMPORAL_COMPATIBILITY")
    assert set(factor.dependency_ids) == {"f1", "f2", "f3", "f4"}


def test_death_conflict_reduces_score_but_retains_proposal():
    rows = [
        ("a", "parent", "parent", "p"),
        ("p", "birth_date", "1850"),
        ("a", "birth_date", "1880"),
    ]
    baseline = infer_relationships(fixture(rows)).proposals[0]
    conflict = infer_relationships(fixture([*rows, ("p", "death_date", "1870")])).proposals[0]
    assert "PARENT_DEATH_CONFLICT" in codes(conflict)
    assert conflict.confidence_percent < baseline.confidence_percent


def test_parental_heuristics_are_configurable():
    ctx = fixture(
        (("a", "parent", "parent", "p"), ("p", "birth_date", "1870"), ("a", "birth_date", "1880"))
    )
    assert "TEMPORAL_CONFLICT" in codes(infer_relationships(ctx).proposals[0])
    assert "TEMPORAL_COMPATIBILITY" in codes(
        infer_relationships(ctx, InferenceConfig(min_parent_age=9)).proposals[0]
    )


@pytest.mark.parametrize(
    ("edges", "bio", "basis", "shared"),
    [
        ([("p", "a"), ("p", "b")], False, "shared_parent", 1),
        ([("p", "a"), ("p", "b"), ("q", "a"), ("q", "b")], False, "shared_parent", 2),
        ([("p", "a"), ("p", "b"), ("q", "a"), ("q", "b")], True, "full", 2),
        ([("p", "a"), ("p", "b"), ("q", "a"), ("r", "b")], True, "half", 1),
    ],
)
def test_reviewed_parents_define_sibling_subtype(edges, bio, basis, shared):
    names = {
        "p": "Иванов Иван Петрович",
        "q": "Петрова Ольга Петровна",
        "r": "Сидорова Нина Павловна",
        "a": "Иванов Павел Иванович",
        "b": "Иванова Анна Ивановна",
    }
    ctx = reviewed(fixture(names=names), edges, bio)
    siblings = kinds(infer_relationships(ctx), "sibling")
    assert len(siblings) == 1
    assert siblings[0].sibling_basis == basis
    assert len(siblings[0].shared_parent_ids) == shared
    assert "SHARED_CONFIRMED_PARENT" in codes(siblings[0])
    assert siblings[0].subject.sex == siblings[0].object.sex == "unknown"


def test_proposed_parents_and_identity_matches_do_not_create_feedback():
    ctx = fixture((("a", "parent", "parent", "p"), ("b", "parent", "parent", "p")))
    assert not kinds(infer_relationships(ctx), "sibling")
    data = ctx.dataset.model_dump()
    data["hypotheses"] = [
        PersonHypothesis(id="match", mention_ids=("a", "b"), basis="same surname").model_dump()
    ]
    result = infer_relationships(build_context(MatchingDataset.model_validate(data)))
    assert len(result.proposals) == 2
    assert all(p.subject.kind == p.object.kind == "mention" for p in result.proposals)


def test_shared_adoptive_parent_does_not_infer_biological_siblings():
    ctx = reviewed(fixture(), [("p", "a", "adoptive_parent"), ("p", "b", "adoptive_parent")])
    assert not kinds(infer_relationships(ctx), "sibling")


@pytest.mark.parametrize(
    ("predicate", "kind"),
    [("adoptive_parent", "adoptive_parent"), ("parent", "parent"), ("spouse", "spouse")],
)
def test_direct_types_remain_distinct(predicate, kind):
    result = infer_relationships(fixture((("a", predicate, "relation", "p"),)))
    assert len(result.proposals) == 1
    p = result.proposals[0]
    assert p.relationship.kind == kind
    assert p.relationship.parentage == "unknown"
    if kind == "adoptive_parent":
        assert (
            p.relationship.adoption_basis == "explicit_adoption" and "ADOPTION_EXPLICIT" in codes(p)
        )


@pytest.mark.parametrize("predicate", ["guardian", "foster_carer", "household", "godparent"])
def test_care_is_not_adoption(predicate):
    assert not infer_relationships(fixture((("a", predicate, "care", "p"),))).proposals


def test_multiple_spouses_children_and_repeated_marriage_events():
    names = {
        "p": "Иванов Иван Петрович",
        "q": "Орлова Ольга Ивановна",
        "r": "Сидорова Нина Павловна",
        "a": "Иванов Павел Иванович",
        "b": "Иванова Анна Ивановна",
    }
    ctx = fixture(
        (
            ("p", "spouse", "event1", "q"),
            ("p", "spouse", "event2", "r"),
            ("p", "spouse", "event3", "q"),
            ("a", "parent", "parent", "q"),
            ("b", "parent", "parent", "r"),
        ),
        names,
    )
    result = infer_relationships(ctx)
    assert len(kinds(result, "spouse")) == 3
    assert len({p.relationship.event_id for p in kinds(result, "spouse")}) == 3
    assert {(p.subject.key, p.object.key) for p in kinds(result, "parent")} == {
        ("q", "a"),
        ("r", "b"),
    }
    assert not {c.code for c in result.conflicts} & {"PARENT_CYCLE", "RELATIONSHIP_TYPES_CONFLICT"}


def test_duplicates_of_fact_and_reverse_symmetric_pair_do_not_increase_score():
    baseline = infer_relationships(fixture((("a", "sibling", "sibling", "b"),)))
    duplicate = infer_relationships(
        fixture((("a", "sibling", "sibling", "b"), ("b", "sibling", "sibling", "a")))
    )
    assert len(duplicate.proposals) == 1
    assert duplicate.proposals[0].confidence_percent == baseline.proposals[0].confidence_percent
    assert len(duplicate.proposals[0].evidence_ids) == 2


def test_cycles_are_reported_without_rejection_or_mutation():
    ctx = fixture(
        (
            ("p", "parent", "parent", "a"),
            ("a", "parent", "parent", "b"),
            ("b", "parent", "parent", "p"),
        )
    )
    result = infer_relationships(ctx)
    assert "PARENT_CYCLE" in {c.code for c in result.conflicts}
    assert len(result.proposals) == 3
    assert all(p.status == "proposed" for p in result.proposals)


def test_inverse_parent_conflict_is_reported():
    result = infer_relationships(
        fixture((("a", "parent", "parent", "p"), ("p", "parent", "parent", "a")))
    )
    assert {"PARENT_CYCLE", "PARENT_DIRECTION_CONFLICT"} <= {c.code for c in result.conflicts}


def test_self_relation_never_becomes_proposal():
    result = infer_relationships(fixture((("a", "parent", "self", "a"),)))
    assert not result.proposals and result.unresolved


def test_reviewed_cycle_is_reported_even_without_proposals():
    ctx = reviewed(fixture(), [("p", "a"), ("a", "p")])
    result = infer_relationships(ctx)
    assert "PARENT_CYCLE" in {c.code for c in result.conflicts}
    assert all(link.status == "researcher_confirmed" for link in ctx.confirmed_links)


@pytest.mark.parametrize("status", ["confirmed", "rejected"])
def test_refresh_preserves_review_and_new_score_fields(status):
    ctx = fixture((("a", "parent", "parent", "p"),))
    p = (
        infer_relationships(ctx)
        .proposals[0]
        .model_copy(update={"status": status, "origin": "manual"})
    )
    current = refresh_current(p, ctx)
    assert current.current and current.factors == p.factors
    new_ctx = reviewed(ctx, [("p", "a")])
    old = refresh_current(p, new_ctx)
    assert not old.current and old.status == status and old.source_refs == p.source_refs


def test_fingerprint_preserves_legacy_empty_context():
    ctx = fixture()
    data = ctx.model_dump(mode="json")
    data.pop("confirmed_links")
    data.pop("source_groups")
    for key in ("inputs", "mentions", "facts", "hypotheses", "identities"):
        data["dataset"][key].sort(key=lambda item: item["id"])
    assert ctx.sha256 == digest(data)


def test_reproducible_under_collection_order_and_configuration_recorded():
    ctx = fixture(
        (("a", "parent", "parent", "p"), ("a", "birth_date", "1880"), ("p", "birth_date", "1850"))
    )
    raw = ctx.dataset.model_dump()
    for key in ("inputs", "mentions", "facts"):
        raw[key] = list(reversed(raw[key]))
    result = infer_relationships(ctx)
    assert result == infer_relationships(build_context(MatchingDataset.model_validate(raw)))
    other = infer_relationships(ctx, InferenceConfig(direct_weight=20))
    assert other.config_sha256 != result.config_sha256
    assert other.proposals[0].confidence_percent < result.proposals[0].confidence_percent


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        (InferenceConfig(max_participants=1), "max_participants"),
        (InferenceConfig(max_context_bytes=1), "max_context_bytes"),
        (InferenceConfig(max_evidence=1), "max_evidence"),
        (InferenceConfig(max_hypotheses=1), "max_hypotheses"),
        (InferenceConfig(time_budget_seconds=1), "time_budget"),
    ],
)
def test_budgets_are_explicit(config, reason, monkeypatch):
    # First read starts the run; subsequent reads deterministically reach its deadline.
    # Other resource budgets run with a frozen, unexpired clock.
    readings = iter([1024.0])
    checkpoint = 1025.0 if reason == "time_budget" else 1024.0
    monkeypatch.setattr(inference, "monotonic", lambda: next(readings, checkpoint))
    result = infer_relationships(
        fixture((("a", "parent", "parent", "p"), ("b", "parent", "parent", "p"))), config
    )
    assert result.truncated and reason in result.truncation_reasons
    assert len(result.proposals) <= config.max_hypotheses
    assert len(result.evidence) <= config.max_evidence


@pytest.mark.parametrize("elapsed", [0.0, 0.5, 1.0, 2.0])
def test_time_budget_checkpoint_boundary(elapsed, monkeypatch):
    readings = iter([1024.0])
    monkeypatch.setattr(inference, "monotonic", lambda: next(readings, 1024.0 + elapsed))
    result = infer_relationships(
        fixture((("a", "parent", "parent", "p"),)),
        InferenceConfig(time_budget_seconds=1),
    )
    assert result.truncated == (elapsed >= 1)
    assert result.truncation_reasons == (("time_budget",) if elapsed >= 1 else ())
    if elapsed < 1:
        assert result.evidence and result.proposals


def test_time_budget_expires_after_partial_scoring(monkeypatch):
    now = [1024.0]
    monkeypatch.setattr(inference, "monotonic", lambda: now[0])
    original = inference._Run.contextual

    def advance_after_first_score(run, *args):
        factors = original(run, *args)
        now[0] = 1025.0
        return factors

    monkeypatch.setattr(inference._Run, "contextual", advance_after_first_score)
    ctx = fixture((("a", "parent", "parent", "p"), ("b", "parent", "parent", "p")))
    result = infer_relationships(ctx, InferenceConfig(time_budget_seconds=1))
    assert result.truncated and result.truncation_reasons == ("time_budget",)
    assert len(result.evidence) == 2 and len(result.proposals) == 1


def test_empty_inference_checks_time_before_indirect_phase(monkeypatch):
    readings = iter([1024.0])
    monkeypatch.setattr(inference, "monotonic", lambda: next(readings, 1025.0))
    result = infer_relationships(fixture(), InferenceConfig(time_budget_seconds=1))
    assert result.truncated and result.truncation_reasons == ("time_budget",)
    assert not result.evidence and not result.proposals


def test_hidden_low_scores_are_kept_in_result():
    result = infer_relationships(
        fixture((("a", "parent", "parent", "p"),)),
        InferenceConfig(direct_weight=1, publication_threshold=90),
    )
    assert len(result.proposals) == 1
    assert result.proposals[0].is_low_confidence and not result.proposals[0].is_publishable


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(min_parent_age=90, max_parent_age=20),
        dict(high_threshold=10),
        dict(time_budget_seconds=float("nan")),
        dict(direct_weight=float("inf")),
    ],
)
def test_invalid_configuration_is_rejected(kwargs):
    with pytest.raises(ValidationError):
        InferenceConfig(**kwargs)


def test_forged_provenance_is_rejected_and_changed_context_is_stale():
    ctx = fixture(
        (("p", "relative", "kin", "a"), ("p", "birth_date", "1850"), ("a", "birth_date", "1880"))
    )
    result = infer_relationships(ctx)
    e = result.evidence[0]
    with pytest.raises(ValueError):
        verify_inference_provenance(e.model_copy(update={"rule": "forged"}), ctx)
    data = ctx.dataset.model_dump()
    data["facts"][0]["revision"] = 2
    changed = build_context(MatchingDataset.model_validate(data))
    assert not refresh_current(result.proposals[0], changed).current


def test_reviewed_provenance_and_endpoints_are_validated():
    ctx = reviewed(fixture(), [("p", "a")])
    raw = ctx.model_dump()
    raw["confirmed_links"][0]["source_refs"][0]["quote"] = "forged quote"
    with pytest.raises(ValidationError):
        RelationshipContext.model_validate(raw)


def test_identical_names_do_not_prove_identity():
    ctx = fixture(
        (("a", "parent", "parent", "p"),),
        names={"p": "Иванов Иван Иванович", "a": "Иванов Иван Иванович"},
    )
    p = infer_relationships(ctx).proposals[0]
    assert p.subject.kind == p.object.kind == "mention"
    assert p.subject.key != p.object.key


def test_unknown_sex_never_guessed_from_name():
    p = infer_relationships(fixture((("a", "sibling", "sibling", "b"),))).proposals[0]
    assert p.subject.sex == p.object.sex == "unknown"
    assert p.view().role == "sibling"


def test_graph_validator_preserves_manual_decisions():
    ctx = fixture((("a", "parent", "parent", "p"),))
    p = (
        extract_direct_evidence(ctx)
        .proposals[0]
        .model_copy(update={"status": "confirmed", "origin": "manual"})
    )
    other = p.model_copy(update={"id": "inverse", "subject": p.object, "object": p.subject})
    before = p.model_dump()
    assert validate_family((p, other))
    assert p.model_dump() == before


def copied_dataset(ctx, *, identical=True, grouped=False):
    raw = ctx.dataset.model_dump()
    other = copy.deepcopy(raw)
    ids = {
        obj["id"]: obj["id"] + "2" for key in ("inputs", "mentions", "facts") for obj in raw[key]
    }
    for version in other["inputs"]:
        version.update(
            id=ids[version["id"]], source_id="source2", document_id="doc2", page_id="page2"
        )
        if not identical:
            version["text"] += "\nIndependent description."
            version["sha256"] = hashlib.sha256(version["text"].encode()).hexdigest()
    for key in ("mentions", "facts"):
        for obj in other[key]:
            obj["id"] = ids[obj["id"]]
            for ref in obj["source_refs"]:
                ref.update(source_id="source2", document_id="doc2", page_id="page2")
            if key == "mentions":
                obj["input_version_ids"] = [ids[v] for v in obj["input_version_ids"]]
            else:
                obj["subject_id"] = ids[obj["subject_id"]]
                if obj["related_mention_id"]:
                    obj["related_mention_id"] = ids[obj["related_mention_id"]]
                obj["depends_on_ids"] = [ids[v] for v in obj["depends_on_ids"]]
    confirm = ResearcherConfirmation(
        researcher_id="researcher",
        confirmed_at=datetime(2020, 1, 1, tzinfo=UTC),
        basis="external review",
    )
    identities = tuple(
        ConfirmedIdentity(
            id="identity_" + m.id,
            person_id="person_" + m.id,
            mention_ids=(m.id, ids[m.id]),
            confirmation=confirm,
        )
        for m in ctx.dataset.mentions
    )
    combined = MatchingDataset(
        inputs=(*ctx.dataset.inputs, *(TextVersion.model_validate(v) for v in other["inputs"])),
        mentions=(*ctx.dataset.mentions, *(Mention.model_validate(m) for m in other["mentions"])),
        facts=(*ctx.dataset.facts, *(Fact.model_validate(f) for f in other["facts"])),
        identities=identities,
    )
    single = build_context(
        ctx.dataset.model_copy(
            update={
                "identities": tuple(
                    i.model_copy(update={"mention_ids": (i.mention_ids[0],)}) for i in identities
                )
            }
        )
    )
    return single, build_context(
        combined, source_groups=(("source", "origin"), ("source2", "origin")) if grouped else ()
    )


@pytest.mark.parametrize(
    ("identical", "grouped", "bonus"),
    [(True, False, False), (False, True, False), (False, False, True)],
)
def test_copies_and_independent_sources(identical, grouped, bonus):
    single, combined = copied_dataset(
        fixture((("a", "parent", "parent", "p"),)), identical=identical, grouped=grouped
    )
    baseline = infer_relationships(single).proposals[0]
    result = infer_relationships(combined)
    assert len(result.proposals) == 1
    p = result.proposals[0]
    assert ("INDEPENDENT_SOURCES" in codes(p)) == bonus
    assert p.confidence_percent == baseline.confidence_percent + (5 if bonus else 0)
    assert len(p.source_refs) == 2 and len(p.evidence_ids) == 2


def test_copied_marriage_event_is_not_a_second_marriage():
    _, copied = copied_dataset(fixture((("a", "spouse", "marriage", "p"),)), grouped=True)
    result = infer_relationships(copied)
    assert len(kinds(result, "spouse")) == 1
    assert len(result.proposals[0].evidence_ids) == 2


@pytest.mark.parametrize("predicate", ["parent", "sibling", "spouse"])
def test_source_denial_reduces_confidence_without_losing_unresolved(predicate):
    baseline = infer_relationships(fixture((("a", predicate, "родственник", "p"),))).proposals[0]
    rows = [
        ("a", predicate, "родственник", "p"),
        (
            "p" if predicate != "parent" else "a",
            predicate,
            "не родственник",
            "a" if predicate != "parent" else "p",
        ),
    ]
    result = infer_relationships(fixture(rows))
    assert len(result.proposals) == 1 and result.unresolved
    assert "SOURCE_DENIAL" in codes(result.proposals[0])
    assert result.proposals[0].confidence_percent < baseline.confidence_percent


def test_negative_relative_context_does_not_generate_parent():
    ctx = fixture(
        (
            ("p", "relative", "не родственник", "a"),
            ("p", "birth_date", "1850"),
            ("a", "birth_date", "1880"),
        )
    )
    assert not infer_relationships(ctx).proposals


def test_alternative_same_role_parents_are_warned_and_not_overwritten():
    result = infer_relationships(
        fixture((("a", "father", "father 1", "p"), ("a", "father", "father 2", "b")))
    )
    assert len(result.proposals) == 2
    assert "ALTERNATIVE_PARENTS" in {c.code for c in result.conflicts}
    assert all("ALTERNATIVE_PARENTS" in codes(p) for p in result.proposals)


def test_biological_and_adoptive_parentage_are_not_collapsed():
    result = infer_relationships(
        fixture(
            (("a", "biological_parent", "parent", "p"), ("a", "adoptive_parent", "parent", "p"))
        )
    )
    assert len(result.proposals) == 2
    assert {(p.relationship.kind, p.relationship.parentage) for p in result.proposals} == {
        ("parent", "biological"),
        ("adoptive_parent", "unknown"),
    }
    assert "PARENTAGE_TYPES_DIFFER" in {c.code for c in result.conflicts}


def test_disputed_reviewed_family_keeps_sibling_proposal_with_conflict():
    ctx = reviewed(fixture(), [("p", "a"), ("p", "b"), ("a", "p")])
    result = infer_relationships(ctx)
    assert kinds(result, "sibling")
    assert "SOURCE_FAMILY_CONFLICT" in codes(kinds(result, "sibling")[0])
    assert all(link.status == "researcher_confirmed" for link in ctx.confirmed_links)


def test_participant_self_identity_does_not_become_sibling():
    ctx = reviewed(fixture(), [("p", "a"), ("p", "b")])
    confirmation = ResearcherConfirmation(
        researcher_id="r", confirmed_at=datetime(2020, 1, 1, tzinfo=UTC), basis="same person"
    )
    dataset = ctx.dataset.model_copy(
        update={
            "identities": (
                ConfirmedIdentity(
                    id="identity",
                    person_id="person",
                    mention_ids=("a", "b"),
                    confirmation=confirmation,
                ),
            )
        }
    )
    assert not kinds(
        infer_relationships(build_context(dataset, confirmed_links=ctx.confirmed_links)), "sibling"
    )


def test_sibling_pair_budget_keeps_already_generated_candidates():
    ctx = fixture(
        names={
            "p": "Иванов Иван Петрович",
            "a": "Иванов Павел Иванович",
            "b": "Иванова Анна Ивановна",
            "c": "Иванова Нина Ивановна",
        }
    )
    ctx = reviewed(ctx, [("p", "a"), ("p", "b"), ("p", "c")])
    result = infer_relationships(ctx, InferenceConfig(max_hypotheses=1))
    assert result.truncated and "max_hypotheses" in result.truncation_reasons
    assert len(kinds(result, "sibling")) == 1


def test_source_contradictions_are_explicit_and_keep_all_alternatives():
    ctx = fixture((("a", "father", "first", "p"), ("a", "father", "second", "b")))
    raw = ctx.dataset.model_dump()
    raw["facts"][0]["contradicts_ids"] = ["f1"]
    result = infer_relationships(build_context(MatchingDataset.model_validate(raw)))
    assert any("SOURCE_CONTRADICTION" in codes(p) for p in result.proposals)
    assert len(result.evidence) == 2


def test_migration_does_not_imply_conflict_and_historical_aliases_support():
    rows = [
        ("a", "parent", "parent", "p"),
        ("a", "residence", "Ленинград"),
        ("p", "residence", "Санкт-Петербург"),
    ]
    ctx = fixture(rows)
    baseline = infer_relationships(ctx).proposals[0]
    p = infer_relationships(
        ctx, InferenceConfig(place_aliases=(("Ленинград", "Санкт-Петербург"),))
    ).proposals[0]
    assert "GEOGRAPHICAL_SUPPORT" not in codes(baseline)
    assert "GEOGRAPHICAL_SUPPORT" in codes(p)
    assert not any("CONFLICT" in code for code in codes(baseline))


def test_self_evidence_returns_a_graph_diagnostic():
    result = infer_relationships(fixture((("a", "parent", "self", "a"),)))
    assert "SELF_RELATIONSHIP" in {c.code for c in result.conflicts}


def test_forged_reviewed_version_metadata_is_rejected():
    ctx = reviewed(fixture(), [("p", "a")])
    raw = ctx.model_dump()
    raw["confirmed_links"][0]["source_refs"][0]["source_url"] = "https://example.invalid/forged"
    with pytest.raises(ValidationError):
        RelationshipContext.model_validate(raw)


def test_stale_input_remains_stale_and_algorithm_does_not_confirm():
    ctx = fixture((("a", "parent", "parent", "p"),))
    data = ctx.dataset.model_copy(update={"input_status": "stale"})
    result = infer_relationships(build_context(data))
    assert result.proposals and all(
        not p.current and p.status == "proposed" for p in result.proposals
    )


def test_multiple_temporal_alternatives_do_not_choose_convenient_date():
    result = infer_relationships(
        fixture(
            (
                ("a", "parent", "parent", "p"),
                ("p", "birth_date", "1850"),
                ("p", "birth_date", "1890"),
                ("a", "birth_date", "1880"),
            )
        )
    )
    assert "TEMPORAL_CONFLICT" in codes(result.proposals[0])
    f = next(f for f in result.proposals[0].factors if f.code == "TEMPORAL_CONFLICT")
    assert f.values["parent_birth"] == [[1850, 1850], [1890, 1890]]


def test_reviewed_order_does_not_change_context_or_output():
    ctx = reviewed(fixture(), [("p", "a"), ("p", "b")])
    other = ctx.model_copy(update={"confirmed_links": tuple(reversed(ctx.confirmed_links))})
    assert ctx.sha256 == other.sha256
    assert infer_relationships(ctx) == infer_relationships(other)


def test_refresh_optionally_checks_scoring_configuration():
    ctx = fixture((("a", "parent", "parent", "p"),))
    config = InferenceConfig()
    p = infer_relationships(ctx, config).proposals[0]
    assert refresh_current(p, ctx, config=config).current
    changed = InferenceConfig(direct_weight=20)
    assert not refresh_current(p, ctx, config=changed).current


@pytest.mark.parametrize(
    ("text", "kind", "adoption"),
    [
        (
            "Иванов Иван Иванович — приёмный сын Петров Петр Петрович.",
            "adoptive_parent",
            "foster_term",
        ),
        (
            "Иванов Иван Иванович — усыновлённый сын Петров Петр Петрович.",
            "adoptive_parent",
            "explicit_adoption",
        ),
        (
            "Иванов Иван Иванович и Петров Петр Петрович венчались в 1891 году.",
            "spouse",
            "unspecified",
        ),
    ],
)
def test_new_api_preserves_real_direct_text_semantics(text, kind, adoption):
    from genealogy_extraction import BaselineExtractor, ExtractionRequest
    from genealogy_matching.relationships import context_from_extraction, verify_provenance

    data = BaselineExtractor().extract(
        ExtractionRequest(
            document_id="doc", page_id="page", source_id="source", input_version_id="v", text=text
        )
    )
    ctx = context_from_extraction(data)
    result = infer_relationships(ctx)
    assert len(result.proposals) == 1
    p = result.proposals[0]
    assert p.relationship.kind == kind and p.relationship.adoption_basis == adoption
    assert p.status == "proposed"
    assert all(verify_provenance(e, ctx) for e in result.evidence)
    if adoption == "foster_term":
        assert "ADOPTION_UNCERTAIN" in codes(p)
    if kind == "spouse":
        assert p.relationship.event_id and p.relationship.date.value == "1891"


def test_marriage_lifetime_and_unknown_dates_are_checked_conservatively():
    from genealogy_matching.models import HistoricalDate
    from genealogy_matching.relationships.inference import _Run

    ctx = fixture(
        (("a", "birth_date", "1850"), ("a", "death_date", "1880"), ("p", "birth_date", "1860"))
    )
    from time import monotonic

    run = _Run(ctx, InferenceConfig(), monotonic())
    factors = run.temporal(
        "a",
        "p",
        RelationshipSpec(kind="spouse", date=HistoricalDate(value="1890", precision="exact")),
    )
    assert any(f.code == "MARRIAGE_TIME_CONFLICT" for f in factors)
    assert not run.temporal("a", "p", RelationshipSpec(kind="spouse"))


def test_two_lifetime_conflicts_keep_both_sources_without_double_penalty():
    result = infer_relationships(
        fixture(
            (
                ("a", "sibling", "sibling", "p"),
                ("p", "birth_date", "1900"),
                ("p", "death_date", "1800"),
                ("a", "birth_date", "1950"),
                ("a", "death_date", "1850"),
            )
        )
    )
    f = next(f for f in result.proposals[0].factors if f.code == "LIFETIME_CONFLICT")
    assert len(f.source_refs) == 4
    assert f.weight == -25
    assert len(f.values["alternatives"]) == 2


def test_half_sibling_explanation_includes_distinct_other_parents():
    ctx = fixture(
        names={
            "p": "Иванов Иван Петрович",
            "q": "Орлова Ольга Ивановна",
            "r": "Сидорова Анна Павловна",
            "a": "Иванов Павел Иванович",
            "b": "Иванов Петр Иванович",
        }
    )
    ctx = reviewed(ctx, [("p", "a"), ("p", "b"), ("q", "a"), ("r", "b")], biological=True)
    p = kinds(infer_relationships(ctx), "sibling")[0]
    assert p.sibling_basis == "half" and len(p.dependency_ids) == 4
    assert {mid for r in p.source_refs for mid in r.mention_ids} == {"p", "q", "r", "a", "b"}


def test_truncated_pairs_keep_all_shared_parents():
    ctx = fixture(
        names={
            "p": "Иванов Иван Петрович",
            "q": "Орлова Ольга Ивановна",
            "a": "Иванов Павел Иванович",
            "b": "Иванов Петр Иванович",
            "c": "Иванова Анна Ивановна",
        }
    )
    ctx = reviewed(
        ctx, [("p", "a"), ("p", "b"), ("p", "c"), ("q", "a"), ("q", "b")], biological=True
    )
    result = infer_relationships(ctx, InferenceConfig(max_hypotheses=1))
    p = result.proposals[0]
    assert result.truncated and p.sibling_basis == "full"
    assert len(p.shared_parent_ids) == 2 and len(p.dependency_ids) == 4


def test_mixed_types_warn_in_both_endpoint_orders():
    result = infer_relationships(
        fixture((("a", "spouse", "marriage", "p"), ("a", "parent", "parent", "p")))
    )
    assert "RELATIONSHIP_TYPES_CONFLICT" in {c.code for c in result.conflicts}


def test_surname_only_supports_an_existing_source_anchor():
    ctx = fixture((("a", "parent", "parent", "p"),))
    p = infer_relationships(ctx).proposals[0]
    assert "SURNAME_SUPPORT" in codes(p)
    assert not infer_relationships(fixture()).proposals


def test_contradictory_supporting_dates_are_not_silent_positive_evidence():
    ctx = fixture(
        (
            ("a", "parent", "parent", "p"),
            ("a", "birth_date", "1880"),
            ("a", "birth_date", "1881"),
            ("p", "birth_date", "1850"),
        )
    )
    raw = ctx.dataset.model_dump()
    raw["facts"][1]["contradicts_ids"] = ["f2"]
    result = infer_relationships(build_context(MatchingDataset.model_validate(raw)))
    assert "SOURCE_CONTRADICTION" in codes(result.proposals[0])
    f = next(f for f in result.proposals[0].factors if f.code == "SOURCE_CONTRADICTION")
    assert "f1" in f.dependency_ids
