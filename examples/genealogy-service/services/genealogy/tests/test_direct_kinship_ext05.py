"""Real extraction/morphology, source occurrences and the existing relationship engine."""

import copy

import pytest
from genealogy_extraction import ExtractionRequest, person_extractor
from genealogy_matching import Fact, MatchingDataset, from_extraction
from genealogy_matching.relationships import (
    build_context,
    context_from_extraction,
    extract_direct_evidence,
    infer_relationships,
    verify_provenance,
)

A = "Иван Петрович Сидоров"
B = "Петр Иванович Петров"
C = "Анна Ивановна Орлова"
D = "Мария Павловна Белова"


def extracted(text, kind=None):
    return person_extractor().extract(
        ExtractionRequest(
            document_id="doc",
            source_id="source",
            page_id="page",
            input_version_id="ocr",
            text=text,
            document_type=kind,
            page_number=1,
        )
    )


def analyze(text, kind=None):
    result = extracted(text, kind)
    ctx = context_from_extraction(result)
    return result, ctx, extract_direct_evidence(ctx)


@pytest.mark.parametrize(
    ("role", "kind", "parent_first"),
    [
        ("отцом", "parent", True),
        ("отца", "parent", True),
        ("матерью", "parent", True),
        ("матери", "parent", True),
        ("сыном", "parent", False),
        ("сына", "parent", False),
        ("дочерью", "parent", False),
        ("дочери", "parent", False),
        ("мужем", "spouse", None),
        ("мужа", "spouse", None),
        ("женою", "spouse", None),
        ("женой", "spouse", None),
        ("братом", "sibling", None),
        ("брата", "sibling", None),
        ("сестрою", "sibling", None),
        ("сестры", "sibling", None),
        ("усыновлённым ребёнком", "adoptive_parent", False),
        ("приёмною дочерью", "adoptive_parent", False),
    ],
)
def test_inflected_terms_use_existing_morphology_without_changing_source(role, kind, parent_first):
    text = f"{A} являлся {role} {B}."
    result, ctx, direct = analyze(text)
    assert len(direct.proposals) == 1
    proposal = direct.proposals[0]
    assert proposal.relationship.kind == kind
    assert proposal.status == "proposed"
    if parent_first is not None:
        assert proposal.subject.label == (A if parent_first else B)
        assert proposal.object.label == (B if parent_first else A)
    assert result.request.text == text
    evidence = next(e for e in direct.evidence if e.can_propose)
    assert evidence.original_term == role
    assert evidence.source_refs[0].quote == text
    assert verify_provenance(evidence, ctx)


@pytest.mark.parametrize(
    ("text", "parent", "child"),
    [
        (f"Отец {A} — {B}.", B, A),
        (f"Сын {A} — {B}.", A, B),
        (f"{A} с сыном {B}.", A, B),
        (f"У {A} сын {B}.", A, B),
        (f"{A} доводился отцом {B}.", A, B),
        (f"{A} съ сыномъ {B}.", A, B),
    ],
)
def test_historical_and_role_first_constructions_keep_direction(text, parent, child):
    _, _, direct = analyze(text)
    assert [(p.subject.label, p.object.label) for p in direct.proposals] == [(parent, child)]
    assert direct.proposals[0].relationship.parentage == "unknown"


@pytest.mark.parametrize(
    ("prefix", "reason"),
    [
        ("Возможно, ", "hypothetical_claim"),
        ("Вероятно, ", "hypothetical_claim"),
        ("По словам писаря ", "reported_claim"),
        ("Не ", "negation"),
    ],
)
def test_hypotheses_reporting_and_denial_are_not_promoted_to_direct_proof(prefix, reason):
    _, _, direct = analyze(f"{prefix}{A} — сын {B}.")
    assert not direct.proposals
    assert any(reason in e.unresolved_reasons for e in direct.unresolved)
    if reason == "hypothetical_claim":
        assert all(e.evidence_type == "indirect" and e.uncertain for e in direct.evidence)


def test_alternative_parent_mentions_and_ambiguous_pronouns_preserve_candidates():
    result, _, direct = analyze(f"{A} — сын {B} или {C}.")
    assert not direct.proposals and direct.unresolved
    assert set(direct.unresolved[0].source_refs[0].mention_ids) == {m.id for m in result.mentions}
    _, _, pronoun = analyze(f"{A}: его брат {B}.")
    assert not pronoun.proposals
    assert "unresolved_pronoun" in pronoun.unresolved[0].unresolved_reasons


@pytest.mark.parametrize("predicate", ["father", "spouse", "sibling", "adoptive_parent"])
def test_a_typed_predicate_without_source_kinship_word_is_not_direct_evidence(predicate):
    result = extracted(f"{A}; {B}.")
    data = from_extraction(result).model_dump()
    a, b = result.mentions
    data["facts"] = [
        Fact(
            id="unsupported",
            subject_id=a.id,
            related_mention_id=b.id,
            predicate=predicate,
            value={"value": None, "precision": "unknown"},
            source_refs=(dict(a.source_refs[0].model_dump(), quote=result.request.text),),
            basis="unverified prediction",
            depends_on_ids=(a.id, b.id, "ocr"),
        ).model_dump()
    ]
    direct = extract_direct_evidence(build_context(MatchingDataset.model_validate(data)))
    assert not direct.proposals
    assert "missing_relation_cue" in direct.unresolved[0].unresolved_reasons
    assert all(e.evidence_type == "indirect" and e.uncertain for e in direct.evidence)


def test_ext04_record_relations_are_transferred_by_dependency_not_name_search():
    result, ctx, direct = analyze(
        f"Запись №1. Рождение\nРодившийся: Николай\nОтец: {A}\nМать: {C}", "metric_book"
    )
    parents = [f for f in ctx.dataset.facts if f.predicate in {"father", "mother"}]
    assert len(parents) == 2 and all(f.related_mention_id for f in parents)
    assert {p.subject.label for p in direct.proposals if p.relationship.kind == "parent"} == {A, C}
    assert all(p.object.label == "Николай" for p in direct.proposals)
    assert result.mentions[0].person_id is None


def test_parent_ocr_error_never_propagates_surname_or_patronymic_to_child():
    result = extracted(f"Запись №1. Рождение\nРодившийся: Николай\nОтец: {A}", "metric_book")
    data = result.model_dump()
    fact = next(f for f in data["facts"] if f["predicate"] == "father")
    fact["value"]["value"] = "Сидор?в Иван Петрович"
    # An unresolved OCR alternative does not cause a name search or inheritance.
    dataset = from_extraction(data)
    assert next(f for f in dataset.facts if f.predicate == "father").related_mention_id is None
    before = copy.deepcopy(dataset.model_dump())
    direct = infer_relationships(build_context(dataset))
    assert not direct.proposals
    assert dataset.model_dump() == before
    child = next(m for m in dataset.mentions if m.original_text == "Николай")
    assert child.parts.surname is None and child.parts.patronymic is None
    assert child.name.original == "Николай"


def test_multiple_spouses_and_explicit_adoption_in_one_household_do_not_infer_mothers():
    text = f"Двор №5\nГлава двора: {A}\nБывшая жена главы двора: {C}\nНынешняя жена главы двора: {D}\nСын главы двора: {B}\nУсыновлённый ребёнок главы двора: Николай"
    result, ctx, direct = analyze(text, "revision_list")
    wives = [p for p in direct.proposals if p.relationship.kind == "spouse"]
    assert len(wives) == 2
    assert {p.relationship.marital_status for p in wives} == {"former", "current"}
    assert len({p.relationship.event_id for p in wives}) == 2
    assert len([p for p in direct.proposals if p.relationship.kind == "adoptive_parent"]) == 1
    parents = [p for p in direct.proposals if p.relationship.kind in {"parent", "adoptive_parent"}]
    assert all(p.subject.label == A for p in parents)
    assert all(p.object.label not in {C, D} for p in parents)
    assert not any(f.predicate == "mother" for f in result.facts)
    for evidence in direct.evidence:
        assert verify_provenance(evidence, ctx)


@pytest.mark.parametrize("role", ["Брат", "Сестра", "Муж", "Усыновлённый ребёнок"])
def test_explicit_household_head_reference_is_record_scoped(role):
    _, _, direct = analyze(
        f"Двор №5\nГлава двора: {A}\n{role} главы двора: {B}\nДвор №6\nГлава двора: {C}",
        "revision_list",
    )
    assert len(direct.proposals) == 1
    assert {direct.proposals[0].subject.label, direct.proposals[0].object.label} == {A, B}
    assert direct.proposals[0].source_refs[0].page_id == "page"
    _, _, ambiguous = analyze(
        f"Двор №5\nГлава двора: {A}\nГлава двора: {C}\n{role} главы двора: {B}", "revision_list"
    )
    assert not ambiguous.proposals
    assert any("ambiguous_record_head" in e.unresolved_reasons for e in ambiguous.unresolved)


def test_wrapped_explicit_pair_requires_one_known_record_and_keeps_original_newline():
    text = f"Двор №5\n{A} — сын\n{B}"
    _, _, direct = analyze(text, "revision_list")
    assert len(direct.proposals) == 1
    assert "сын\n" in direct.proposals[0].source_refs[0].quote
    _, _, unknown = analyze(f"{A} — сын\n{B}")
    assert not unknown.proposals
    _, _, separate = analyze(f"Двор №5\n{A} — сын\nДвор №6\n{B}", "revision_list")
    assert not separate.proposals


def test_metric_marriage_roles_feed_existing_evidence_engine():
    _, ctx, direct = analyze(
        f"Запись №12. Брак\nЖених: {A}\nНевеста: {C}\nДата брака: 1860 года", "metric_book"
    )
    assert len(direct.proposals) == 1 and direct.proposals[0].relationship.kind == "spouse"
    assert direct.proposals[0].source_refs[0].fact_ids
    assert any(e.rule == "record:metric-marriage" and e.can_propose for e in direct.evidence)
    assert verify_provenance(next(e for e in direct.evidence if e.can_propose), ctx)


def test_children_of_different_mothers_keep_their_own_explicit_record_parents():
    text = (
        f"Запись №1. Рождение\nРодившийся: Николай\nОтец: {A}\nМать: {C}\n"
        f"Запись №2. Рождение\nРодившийся: Павел\nОтец: {A}\nМать: {D}"
    )
    result, ctx, direct = analyze(text, "metric_book")
    assert len(direct.proposals) == 4
    assert {p.subject.label for p in direct.proposals if p.object.label == "Николай"} == {A, C}
    assert {p.subject.label for p in direct.proposals if p.object.label == "Павел"} == {A, D}
    assert len([m for m in result.mentions if m.original_text == A]) == 2
    assert len(infer_relationships(ctx).proposals) == 4


def test_same_surnames_patronymics_and_household_without_kinship_never_create_direct_edges():
    _, _, direct = analyze(
        "Двор №5\nИван Петрович Сидоров 40 лет\nПетр Иванович Сидоров 10 лет", "revision_list"
    )
    assert not direct.proposals


def test_repeated_occurrences_and_historical_spelling_remain_independent_and_immutable():
    result, ctx, direct = analyze(f"{A} — сын {B}; {A} — сын {B}.")
    assert len(result.mentions) == 4 and len(direct.proposals) == 2
    before = copy.deepcopy(ctx.model_dump())
    assert infer_relationships(ctx).proposals
    assert ctx.model_dump() == before
