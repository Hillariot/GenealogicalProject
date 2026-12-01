"""Synthetic adversarial regressions over existing C-01/C-02/C-04 interfaces."""

import pytest
from genealogy_matching import (
    CollectionCandidateSource,
    MatchingEngine,
    NameParts,
    ScoreConfig,
    SearchConfig,
    compare_names,
    compare_records,
)
from genealogy_matching.graph import GraphInput, GraphUpdate, build_graph, plan_update, reassess
from genealogy_matching.graph.adapters import from_proposal
from genealogy_matching.relationships import InferenceConfig, infer_relationships
from test_graph_scale import combine, contexts, synthetic
from test_matching import codes, record
from test_relationship_inference import fixture


@pytest.mark.parametrize(
    "component,left,right",
    [
        ("given_name", "Иваномъ", "Иван"),
        ("patronymic", "Ивановичемъ", "Иванович"),
        ("surname", "Петровой", "Петрова"),
        ("given_name", "Іоанномъ", "Иван"),
        ("given_name", "Марии", "Марией"),
        ("given_name", "Иваном", "Ивану"),
    ],
)
def test_direct_historical_case_readings_are_explained_hypotheses(component, left, right):
    result = compare_names(
        None,
        None,
        left_parts=NameParts(**{component: left}),
        right_parts=NameParts(**{component: right}),
    )
    comparison = getattr(result, component)
    assert comparison.kind == "tentative" and comparison.explanations
    assert comparison.left.original == left and comparison.right.original == right
    assert result.identity_status == "unassessed"


@pytest.mark.parametrize(
    "short,full,kind",
    [
        ("Мих.", "Михаил", "abbreviation"),
        ("Никол.", "Николай", "abbreviation"),
        ("Алекс.", "Александр", "tentative"),
        ("Алекс.", "Алексей", "tentative"),
    ],
)
def test_reviewable_abbreviations_do_not_expand_initials(short, full, kind):
    result = compare_names(
        None, None, left_parts=NameParts(given_name=short), right_parts=NameParts(given_name=full)
    )
    assert result.given_name.kind == kind
    assert (
        compare_names(
            None,
            None,
            left_parts=NameParts(given_name="И."),
            right_parts=NameParts(given_name="Иван"),
        ).given_name.kind
        == "insufficient"
    )


def test_shared_short_form_does_not_make_two_names_equivalent():
    result = compare_names(
        None,
        None,
        left_parts=NameParts(given_name="Алексей"),
        right_parts=NameParts(given_name="Александр"),
    )
    assert result.given_name.kind == "different"


def test_incomplete_name_is_retrieved_with_corrobating_facts():
    query = record(name="Иван", parts=False, facts=(("birth_date", "1850"), ("residence", "Тула")))
    target = record("target", facts=(("birth_date", "1850"), ("residence", "Тула")))
    result = MatchingEngine(CollectionCandidateSource([target])).search(query)
    match = result.candidates[0]
    assert match.candidate_id == "target"
    assert "NAME_SURNAME_INSUFFICIENT" in codes(match)
    assert not match.contradictions


def test_name_only_custom_weights_are_capped_with_additive_explanation():
    cfg = ScoreConfig(
        full=100,
        surname=0,
        given_name=0,
        patronymic=0,
        birth=0,
        death=0,
        age=0,
        location=0,
        relative=0,
        social=0,
    )
    match = compare_records(record(), record("other"), config=cfg)
    assert match.score == 40
    assert "NAME_ONLY_SCORE_CAP" in codes(match)
    assert sum(e.impact for e in match.explanations) == pytest.approx(match.score)


def test_exact_parent_conflict_limits_even_rich_namesake_matches():
    shared = (
        ("birth_date", "1850"),
        ("death_date", "1900"),
        ("residence", "Тула"),
        ("occupation", "кузнец"),
        ("mother", "Анна Сидорова"),
    )
    query = record(facts=(*shared, ("father", "Иван Петров")))
    other = record("other", facts=(*shared, ("father", "Степан Сидоров")))
    match = compare_records(query, other)
    assert "FATHER_CONFLICT" in codes(match) and match.score <= 25
    conflict = next(e for e in match.contradictions if e.code == "FATHER_CONFLICT")
    assert {e.fact_id for e in conflict.evidence} == {"fact-q-5", "fact-other-5"}
    assert sum(e.impact for e in match.explanations) == pytest.approx(match.score)


@pytest.mark.parametrize(
    "parents",
    [
        (),
        (("father", None, "unknown"),),
        (("father", "И."),),
        (("father", "..."),),
        (("father", "Неиз? Сидор?"),),
        (("father", "Иван Петров"), ("father", "Степан Сидоров")),
    ],
)
def test_missing_or_ambiguous_parents_are_not_identity_contradictions(parents):
    query = record(facts=(("father", "Иван Петров"),))
    assert "FATHER_CONFLICT" not in codes(compare_records(query, record("other", facts=parents)))


def test_parent_historical_spelling_is_not_a_conflict():
    match = compare_records(
        record(facts=(("father", "Иван Петров"),)),
        record("other", facts=(("father", "Иваномъ Петровымъ"),)),
    )
    assert "FATHER_CONFLICT" not in codes(match)


def test_rare_context_survives_candidate_budget_among_namesakes():
    query = record(facts=(("birth_date", "1850"), ("residence", "Тула")))
    target = record("target", "Петров Иван", facts=(("birth_date", "1850"), ("residence", "Тула")))
    distractors = [record(f"other-{i}") for i in range(50)]
    result = MatchingEngine(CollectionCandidateSource([*distractors, target])).search(
        query, SearchConfig(max_candidates=1)
    )
    assert result.candidates[0].candidate_id == "target"
    assert result.checked_candidates == 1 and result.truncated


def test_age_and_birth_date_share_index_blocks_without_name():
    query = record(name="", parts=False, facts=(("birth_date", "1850"),))
    target = record("target", "", parts=False, facts=(("age", "30"), ("document_date", "1880")))
    result = MatchingEngine(CollectionCandidateSource([target])).search(query)
    assert result.candidates[0].candidate_id == "target"
    assert "AGE_CONSISTENT" in codes(result.candidates[0])


def test_documented_surname_change_keeps_provenance_and_proposal_status():
    query = record(name="Сидорова Анна", parts=False)
    target = record("target", "Петрова Анна", parts=False, aliases=("Сидорова Анна",))
    result = MatchingEngine(CollectionCandidateSource([target])).search(query)
    match = result.candidates[0]
    assert "NAME_VARIANT_MATCH" in codes(match) and match.status == "proposed"
    explanation = next(e for e in match.explanations if e.code == "NAME_VARIANT_MATCH")
    assert explanation.evidence and explanation.left_values[0]["refs"]


def test_parent_and_sibling_claims_are_quarantined_for_review():
    ctx = fixture((("a", "father", "parent", "p"), ("p", "sibling", "sibling", "a")))
    result = infer_relationships(ctx)
    assert "PARENT_SIBLING_CONFLICT" in {c.code for c in result.conflicts}
    assert result.proposals and all(not p.is_publishable for p in result.proposals)
    assert all(p.status == "proposed" for p in result.proposals)


def test_adoption_checks_overlapping_lifetimes_without_biological_age_rule():
    rows = (
        ("p", "adoptive_child", "adoption", "a"),
        ("p", "birth_date", "1870"),
        ("a", "birth_date", "1875"),
    )
    normal = infer_relationships(fixture(rows)).proposals[0]
    assert "TEMPORAL_CONFLICT" not in {f.code for f in normal.factors}
    impossible = infer_relationships(fixture((*rows, ("a", "death_date", "1860")))).proposals[0]
    assert "ADOPTION_LIFETIME_CONFLICT" in {f.code for f in impossible.factors}
    assert not impossible.is_publishable


def test_contradictory_relation_cannot_publish_with_high_weights_or_zero_threshold():
    ctx = fixture(
        (("a", "father", "parent", "p"), ("p", "birth_date", "1900"), ("a", "birth_date", "1850"))
    )
    config = InferenceConfig(direct_weight=100, conflict_penalty=0, publication_threshold=0)
    proposal = infer_relationships(ctx, config).proposals[0]
    assert not proposal.is_publishable and proposal.confidence_percent >= 35
    relation = from_proposal(proposal, revision_id="calculation")
    graph = build_graph(
        GraphInput(datasets=(ctx.dataset,), relations=(relation,), source_revision="v")
    )
    assert not graph.projection()
    assert graph.projection(include_weak=True) and graph.projection(audit=True)


@pytest.mark.parametrize("keep_old_relations", [False, True])
def test_deleting_last_document_updates_graph_and_preserves_previous_history(keep_old_relations):
    source = synthetic(3)
    previous = build_graph(source)
    latest = GraphInput(
        datasets=(),
        source_revision="deleted",
        relations=source.relations if keep_old_relations else (),
    )
    update = reassess(previous, latest, ())
    assert update.applied and not update.snapshot.nodes and not update.snapshot.edges
    assert update.previous == previous and update.previous.sources == previous.sources
    assert update.snapshot.previous_snapshot_id == previous.snapshot_id
    assert len(update.difference.removed_nodes) == 3
    assert GraphUpdate.model_validate_json(update.model_dump_json()) == update
    assert not reassess(update.snapshot, latest, ()).applied


def test_deleting_one_branch_keeps_unaffected_branch_without_inference():
    a, b = synthetic(3, prefix="a"), synthetic(3, prefix="b")
    previous = build_graph(combine(a, b))
    update = reassess(previous, b, ())
    assert update.applied and update.plan.document_ids == ("a-doc",)
    assert update.snapshot.nodes == build_graph(b).nodes
    assert update.snapshot.edges == build_graph(b).edges
    assert not update.inference_results


def test_removing_mention_drops_dangling_relations_and_retains_history():
    source = synthetic(3)
    ds = source.datasets[0]
    removed = ds.mentions[-1].id
    changed = type(ds).model_validate(
        {
            **ds.model_dump(),
            "mentions": tuple(m for m in ds.mentions if m.id != removed),
            "identities": tuple(i for i in ds.identities if removed not in i.mention_ids),
        }
    )
    latest = GraphInput(
        datasets=(changed,),
        relations=source.relations,
        source_revision="removed",
    )
    previous = build_graph(source)
    plan = plan_update(previous, latest)
    update = reassess(previous, latest, contexts(latest, plan))
    assert update.applied and len(update.snapshot.nodes) == 2
    assert all(removed not in n.mention_ids for n in update.snapshot.nodes)
    assert len(update.previous.nodes) == 3


def test_source_deletion_does_not_hide_new_invalid_relation_ids():
    source = synthetic(3)
    invalid = source.relations[0].model_copy(update={"relation_id": "new-orphan"})
    latest = GraphInput(datasets=(), relations=(invalid,), source_revision="deleted")
    with pytest.raises(ValueError, match="New relation refers to missing mention"):
        reassess(build_graph(source), latest, ())
