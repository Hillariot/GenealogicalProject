"""Connected synthetic people; real C-01/C-02 contracts, no recursion or network."""

import hashlib
from datetime import UTC, datetime

import pytest
from genealogy_matching.graph import (
    GraphInput,
    GraphRelation,
    GraphTraversal,
    GraphUpdate,
    TraversalLimits,
    TraversalOptions,
    TraversalState,
    UpdateLimits,
    build_graph,
    plan_update,
    reassess,
)
from genealogy_matching.graph.adapters import from_confirmed_kinship, from_proposal
from genealogy_matching.models import (
    ConfirmedIdentity,
    Fact,
    MatchingDataset,
    Mention,
    ResearcherConfirmation,
    SourceRef,
    TextVersion,
    UncertainValue,
)
from genealogy_matching.relationships import (
    ConfirmedKinship,
    RelationshipSpec,
    build_context,
    infer_relationships,
)
from genealogy_matching.relationships.engine import _ref


def synthetic(n=1000, shape="chain", prefix="s"):
    names = [f"Человек {i:04}" for i in range(n)]
    text = "\n".join(names) + "\n1860 30 Тула"
    v = TextVersion(
        id=prefix + "-v",
        source_id=prefix + "-source",
        document_id=prefix + "-doc",
        page_id=prefix + "-page",
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
    )

    def source(quote):
        return SourceRef(
            source_id=v.source_id, document_id=v.document_id, page_id=v.page_id, quote=quote
        )

    mentions = tuple(
        Mention(
            id=f"{prefix}-m{i}",
            name=UncertainValue(value=name, precision="exact", original=name),
            original_text=name,
            source_refs=(source(name),),
            input_version_ids=(v.id,),
        )
        for i, name in enumerate(names)
    )
    confirmation = ResearcherConfirmation(
        researcher_id="synthetic-researcher",
        confirmed_at=datetime(2026, 1, 1, tzinfo=UTC),
        basis="synthetic reference identities",
    )
    identities = tuple(
        ConfirmedIdentity(
            id=f"{prefix}-identity{i}",
            person_id=f"{prefix}-person{i}",
            mention_ids=(m.id,),
            confirmation=confirmation,
        )
        for i, m in enumerate(mentions)
    )
    fact = Fact(
        id=prefix + "-fact",
        subject_id=mentions[0].id,
        predicate="age",
        value=UncertainValue(value="30", precision="exact"),
        source_refs=(source("1860 30 Тула"),),
        basis="synthetic source",
        depends_on_ids=(mentions[0].id, v.id),
    )
    ds = MatchingDataset(inputs=(v,), mentions=mentions, identities=identities, facts=(fact,))
    ref = _ref(ds, v, quote="1860 30 Тула")
    relations = []
    for i in range(1, n):
        parent = i - 1 if shape == "chain" else (i - 1) // 2
        relations.append(
            GraphRelation(
                relation_id=f"{prefix}-r{i}",
                revision_id=f"{prefix}-rv{i}",
                subject_id=mentions[parent].id,
                object_id=mentions[i].id,
                relationship=RelationshipSpec(kind="parent"),
                confidence_percent=60,
                current=True,
                source_refs=(ref,),
            )
        )
    if shape == "complex" and n >= 6:
        for i, (a, b, kind, event) in enumerate(
            [
                (0, 2, "spouse", "marriage1"),
                (2, 0, "spouse", "marriage1"),
                (0, 2, "spouse", "marriage2"),
                (0, 3, "spouse", "marriage3"),
                (5, 0, "parent", None),
                (1, 4, "adoptive_parent", None),
            ]
        ):
            relations.append(
                GraphRelation(
                    relation_id=f"{prefix}-extra{i}",
                    revision_id=f"{prefix}-ev{i}",
                    subject_id=mentions[a].id,
                    object_id=mentions[b].id,
                    relationship=RelationshipSpec(kind=kind, event_id=event),
                    confidence_percent=60,
                    current=True,
                    source_refs=(ref,),
                )
            )
    return GraphInput(
        datasets=(ds,), relations=tuple(relations), source_revision=prefix + "-checkpoint"
    )


def combine(*items):
    return GraphInput(
        datasets=tuple(d for i in items for d in i.datasets),
        relations=tuple(r for i in items for r in i.relations),
        source_revision="combined",
    )


def corrected(data, kind="age"):
    ds = data.datasets[0]
    raw = ds.model_dump()
    if kind in {"name", "patronymic"}:
        mentions = list(ds.mentions)
        m = mentions[0]
        mentions[0] = (
            m.model_copy(update={"name": m.name.model_copy(update={"value": "Исправленное имя"})})
            if kind == "name"
            else m.model_copy(
                update={"parts": m.parts.model_copy(update={"patronymic": "Иванович"})}
            )
        )
        raw["mentions"] = mentions
    elif kind in {"age", "birth_date", "place", "add_fact", "remove_fact"}:
        f = ds.facts[0]
        if kind == "remove_fact":
            raw["facts"] = ()
        elif kind == "add_fact":
            raw["facts"] = (*ds.facts, f.model_copy(update={"id": f.id + "-new"}))
        else:
            raw["facts"] = (
                f.model_copy(
                    update={
                        "predicate": {
                            "age": "age",
                            "birth_date": "birth_date",
                            "place": "birth_place",
                        }[kind],
                        "value": UncertainValue(
                            value={"age": "31", "birth_date": "1861", "place": "Москва"}[kind],
                            precision="exact",
                        ),
                        "revision": 2,
                    }
                ),
            )
    elif kind == "extraction":
        raw["extraction_version_id"] = "extraction-next"
        raw["artifact_sha256"] = "a" * 64
    elif kind == "ocr":
        version = ds.inputs[0]
        raw["inputs"] = (version.model_copy(update={"id": version.id + "-next"}),)
        raw["mentions"] = tuple(
            m.model_copy(update={"input_version_ids": (version.id + "-next",)}) for m in ds.mentions
        )
        raw["facts"] = tuple(
            f.model_copy(
                update={
                    "depends_on_ids": tuple(
                        version.id + "-next" if x == version.id else x for x in f.depends_on_ids
                    )
                }
            )
            for f in ds.facts
        )
    changed = MatchingDataset.model_validate(raw)
    return GraphInput(
        **{
            **data.model_dump(),
            "datasets": (changed, *data.datasets[1:]),
            "source_revision": "corrected",
        }
    )


def contexts(latest, plan, links=()):
    return tuple(
        build_context(
            ds,
            confirmed_links=tuple(
                link
                for link in links
                if {link.subject_id, link.object_id} <= {m.id for m in ds.mentions}
            ),
        )
        for ds in latest.datasets
        if {v.document_id for v in ds.inputs} & set(plan.document_ids)
    )


@pytest.mark.parametrize("shape", ["chain", "branch", "complex"])
def test_full_1000_connected(shape):
    graph = build_graph(synthetic(shape=shape))
    walk = GraphTraversal(graph).walk("person:s-person0")
    assert not walk.truncated and len(walk.nodes) == 1000
    assert len(walk.edges) == len(graph.edges)
    assert len({n.key for n in walk.nodes}) == 1000
    assert all(n.identity_kind == "confirmed_person" for n in walk.nodes)
    assert walk == GraphTraversal(graph).walk("person:s-person0")


@pytest.mark.parametrize(
    "limits",
    [
        TraversalLimits(max_nodes=11),
        TraversalLimits(max_edges=9),
        TraversalLimits(max_neighbors=7),
        TraversalLimits(max_steps=13),
    ],
)
def test_continuation_visits_all_1000_without_repetition(limits):
    g = build_graph(synthetic(shape="complex"))
    index = GraphTraversal(g)
    state = None
    nodes = []
    edges = []
    for _ in range(5000):
        part = index.walk("person:s-person0", limits=limits, continuation=state)
        nodes.extend(n.key for n in part.nodes)
        edges.extend(e.key for e in part.edges)
        assert len(part.nodes) <= limits.max_nodes and len(part.edges) <= limits.max_edges
        state = (
            TraversalState.model_validate_json(part.continuation.model_dump_json())
            if part.continuation
            else None
        )
        if state is None:
            assert not part.truncated
            break
        assert part.truncated and part.warnings
    else:
        pytest.fail("Continuation failed to complete")
    assert len(nodes) == len(set(nodes)) == 1000
    assert len(edges) == len(set(edges)) == len(g.edges)


@pytest.mark.parametrize(
    "mode,center,expected",
    [("ancestors", 4, 5), ("descendants", 0, 7), ("spouses", 0, 1), ("neighbors", 3, 3)],
)
def test_direction_modes(mode, center, expected):
    g = build_graph(synthetic(7))
    result = GraphTraversal(g, TraversalOptions(mode=mode)).walk(f"person:s-person{center}")
    assert len(result.nodes) == expected
    if mode == "neighbors":
        assert not result.truncated


def test_limits_depth_time_and_stale_cursor():
    g = build_graph(synthetic(8))
    index = GraphTraversal(g)
    part = index.walk("person:s-person0", limits=TraversalLimits(max_nodes=2))
    other = build_graph(corrected(synthetic(8)))
    with pytest.raises(ValueError, match="Stale"):
        GraphTraversal(other).walk("person:s-person0", continuation=part.continuation)
    bounded = GraphTraversal(g, TraversalOptions(max_depth=2)).walk("person:s-person0")
    assert (
        bounded.reasons == ("max_depth",)
        and bounded.continuation is None
        and len(bounded.nodes) == 3
    )
    times = iter([0, 0, 2])
    timed = index.walk(
        "person:s-person0", limits=TraversalLimits(time_budget_seconds=1), clock=lambda: next(times)
    )
    assert timed.reasons == ("time_budget_seconds",)
    done = index.walk("person:s-person0", continuation=timed.continuation)
    assert done.total_nodes == 8


def test_spouse_crossing_adoption_and_cycle():
    g = build_graph(synthetic(9, "complex"))
    spouses = GraphTraversal(g, TraversalOptions(mode="spouses")).walk("person:s-person0")
    assert {n.key for n in spouses.nodes} == {
        "person:s-person0",
        "person:s-person2",
        "person:s-person3",
    }
    result = GraphTraversal(g, TraversalOptions(mode="descendants", through_spouses=True)).walk(
        "person:s-person0"
    )
    assert any(e.relationship.kind == "adoptive_parent" for e in result.edges)
    assert len(result.nodes) == 9


@pytest.mark.parametrize(
    "kind",
    [
        "name",
        "patronymic",
        "age",
        "birth_date",
        "place",
        "add_fact",
        "remove_fact",
        "extraction",
        "ocr",
    ],
)
def test_corrections_reanalyze_only_affected_branch_and_preserve_history(kind):
    data = combine(synthetic(5, prefix="a"), synthetic(5, prefix="b"))
    previous = build_graph(data)
    latest = corrected(data, kind)
    plan = plan_update(previous, latest)
    assert plan.document_ids == ("a-doc",)
    update = reassess(previous, latest, contexts(latest, plan), plan=plan)
    assert update.applied and update.snapshot.previous_snapshot_id == previous.snapshot_id
    assert update.previous == previous
    assert [n for n in update.snapshot.nodes if n.key.startswith("person:b-")] == [
        n for n in previous.nodes if n.key.startswith("person:b-")
    ]
    assert [e for e in update.snapshot.edges if e.source.startswith("person:b-")] == [
        e for e in previous.edges if e.source.startswith("person:b-")
    ]
    assert GraphUpdate.model_validate_json(update.model_dump_json()) == update
    again = reassess(update.snapshot, latest, ())
    assert not again.applied and again.snapshot == update.snapshot


def reviewed_family():
    data = synthetic(3)
    ds = data.datasets[0]
    confirmation = ds.identities[0].confirmation
    links = tuple(
        ConfirmedKinship(
            id=f"parent{i}",
            subject_id="s-m0",
            object_id=f"s-m{i}",
            relationship=RelationshipSpec(kind="parent"),
            source_refs=(_ref(ds, ds.inputs[0], quote="1860 30 Тула"),),
            confirmation=confirmation,
        )
        for i in (1, 2)
    )
    rels = tuple(from_confirmed_kinship(link, ds) for link in links)
    # Real C-02 sibling factors carry the parent relation dependency IDs.
    result = infer_relationships(build_context(ds, confirmed_links=links))
    automatic = tuple(from_proposal(p, revision_id="old-c02") for p in result.proposals)
    return GraphInput(
        datasets=data.datasets, relations=(*rels, *automatic), source_revision="reviewed"
    ), links


def test_rejected_parent_recalculates_sibling_and_preserves_decisions():
    data, links = reviewed_family()
    previous = build_graph(data)
    sibling = next(r for r in data.relations if r.relationship.kind == "sibling")
    assert {"parent1", "parent2"} <= set(sibling.evidence[0]["c02_proposal"]["dependency_ids"])
    rels = tuple(
        r.model_copy(update={"status": "rejected"}) if r.relation_id == "parent2" else r
        for r in data.relations
    )
    latest = GraphInput(**{**data.model_dump(), "relations": rels})
    plan = plan_update(previous, latest)
    assert sibling.relation_id in plan.affected_relation_ids
    update = reassess(previous, latest, contexts(latest, plan, links[:1]))
    current = {r.relation_id: r for e in update.snapshot.edges for r in e.assertions}
    assert current["parent2"].status == "rejected" and current["parent1"].status == "confirmed"
    assert not current[sibling.relation_id].current
    assert not any(r.relationship.kind == "sibling" for r in update.automatic_candidates)


def test_confirmed_semantics_stale_and_new_marriage():
    data, links = reviewed_family()
    previous = build_graph(data)
    latest = corrected(data, "extraction")
    # Current reviewed parents retain their old evidence, separately stale.
    plan = plan_update(previous, latest)
    update = reassess(previous, latest, contexts(latest, plan))
    retained = [
        r for e in update.snapshot.edges for r in e.assertions if r.relation_id == "parent1"
    ][0]
    assert retained.status == "confirmed" and not retained.current
    assert retained.reviewed_revision_id == "parent1"


def test_simultaneous_corrections_and_conflicts():
    data = combine(synthetic(4, prefix="a"), synthetic(4, prefix="b"))
    previous = build_graph(data)
    first = corrected(data, "name")
    second = corrected(
        GraphInput(datasets=(data.datasets[1],), relations=(), source_revision="b"), "place"
    )
    latest = GraphInput(
        **{**first.model_dump(), "datasets": (first.datasets[0], second.datasets[0])}
    )
    plan = plan_update(previous, latest)
    assert plan.document_ids == ("a-doc", "b-doc")
    assert reassess(previous, latest, contexts(latest, plan)).applied
    with pytest.raises(ValueError, match="Stale"):
        plan_update(previous, latest, expected_snapshot_id="f" * 64)
    with pytest.raises(ValueError, match="Stale"):
        reassess(
            previous,
            latest,
            contexts(latest, plan),
            plan=plan.model_copy(update={"target_fingerprint": "e" * 64}),
        )
    blocked = plan_update(previous, latest, limits=UpdateLimits(max_documents=1))
    assert blocked.blocked
    assert not reassess(previous, latest, (), limits=UpdateLimits(max_documents=1)).applied


def test_obsolete_review_context_and_input_fingerprint_no_feedback():
    data, links = reviewed_family()
    previous = build_graph(data)
    latest = GraphInput(
        **{
            **data.model_dump(),
            "relations": tuple(
                r.model_copy(update={"status": "rejected"}) if r.relation_id == "parent2" else r
                for r in data.relations
            ),
        }
    )
    plan = plan_update(previous, latest)
    with pytest.raises(ValueError, match="obsolete"):
        reassess(previous, latest, contexts(latest, plan, links))
    unchanged = GraphInput(**{**data.model_dump(), "source_revision": "index-only-refresh"})
    assert plan_update(previous, unchanged).action == "none"


def test_new_marriage_event_preserves_prior_review():
    data, links = reviewed_family()
    previous = build_graph(data)
    ds = data.datasets[0]
    wedding = ConfirmedKinship(
        id="wedding",
        subject_id="s-m1",
        object_id="s-m2",
        relationship=RelationshipSpec(kind="spouse", event_id="new-marriage"),
        source_refs=links[0].source_refs,
        confirmation=links[0].confirmation,
    )
    latest = GraphInput(
        **{**data.model_dump(), "relations": (*data.relations, from_confirmed_kinship(wedding, ds))}
    )
    plan = plan_update(previous, latest)
    update = reassess(previous, latest, contexts(latest, plan, (*links, wedding)))
    assert any(e.relationship.event_id == "new-marriage" for e in update.snapshot.edges)
    assert any(e.assertions[0].status == "confirmed" for e in update.snapshot.edges)


def test_1000_connected_updates_one_fact_and_identity_change():
    from genealogy_matching.graph import IdentityDecision, dataset_fingerprint

    parts = [synthetic(10, prefix=f"d{i}") for i in range(100)]
    data = combine(*parts)
    bridges = []
    for i in range(99):
        base = parts[i].relations[0]
        bridges.append(
            base.model_copy(
                update={
                    "relation_id": f"bridge{i}",
                    "subject_id": f"d{i}-m9",
                    "object_id": f"d{i + 1}-m0",
                    "relationship": RelationshipSpec(kind="spouse"),
                }
            )
        )
    data = GraphInput(**{**data.model_dump(), "relations": (*data.relations, *bridges)})
    previous = build_graph(data)
    assert len(GraphTraversal(previous).walk("person:d0-person0").nodes) == 1000
    latest = corrected(data)
    plan = plan_update(previous, latest)
    assert 0 < len(plan.document_ids) < 100
    update = reassess(previous, latest, contexts(latest, plan))
    assert update.applied and len(update.snapshot.nodes) == 1000
    decision = IdentityDecision(
        proposal_id="identity-change",
        revision_id="iv",
        decision_id="id",
        left="d0-m0",
        right="d1-m0",
        status="confirmed",
        current=True,
        input_fingerprints=(
            dataset_fingerprint(data.datasets[0]),
            dataset_fingerprint(data.datasets[1]),
        ),
    )
    changed = GraphInput(**{**data.model_dump(), "identities": (decision,)})
    expanded = plan_update(previous, changed)
    assert len(expanded.document_ids) == 100 and expanded.diagnostics


@pytest.mark.parametrize("status,expected", [("confirmed", 2), ("rejected", 3)])
def test_identity_decision_reassesses_projection_without_new_person_ids(status, expected):
    from genealogy_matching.graph import IdentityDecision, dataset_fingerprint

    data = synthetic(3)
    ds = MatchingDataset.model_validate({**data.datasets[0].model_dump(), "identities": ()})
    data = GraphInput(**{**data.model_dump(), "datasets": (ds,)})
    previous = build_graph(data)
    decision = IdentityDecision(
        proposal_id="match",
        revision_id="mv",
        decision_id="md",
        left="s-m0",
        right="s-m1",
        status=status,
        current=True,
        input_fingerprints=(dataset_fingerprint(ds),),
    )
    latest = GraphInput(**{**data.model_dump(), "identities": (decision,)})
    plan = plan_update(previous, latest)
    result = reassess(previous, latest, contexts(latest, plan))
    assert result.applied and len(result.snapshot.nodes) == expected
    assert all(n.person_id is None for n in result.snapshot.nodes)


def test_stale_inputs_incomplete_context_and_c02_limits_fail_closed():
    from genealogy_matching.relationships import InferenceConfig

    data = synthetic(4)
    previous = build_graph(data)
    latest = corrected(data)
    plan = plan_update(previous, latest)
    blocked = GraphInput(
        **{
            **latest.model_dump(),
            "datasets": (latest.datasets[0].model_copy(update={"input_status": "stale"}),),
        }
    )
    assert plan_update(previous, blocked).blocked
    assert not reassess(previous, latest, ()).applied
    config = InferenceConfig(max_participants=2)
    result = reassess(previous, latest, contexts(latest, plan), config=config)
    assert not result.applied and "max_participants" in result.diagnostics
    obsolete = build_context(data.datasets[0])
    with pytest.raises(ValueError, match="current source"):
        reassess(previous, latest, (obsolete,))


def test_source_registry_identity_expands_both_family_components():
    first = synthetic(3, prefix="a")
    second = synthetic(3, prefix="b")
    data = combine(first, second)
    previous = build_graph(data)
    raw = second.datasets[0].model_dump()
    raw["identities"] = tuple(
        i.model_copy(update={"person_id": "a-person0"}) if i.mention_ids == ("b-m0",) else i
        for i in second.datasets[0].identities
    )
    latest = GraphInput(
        **{
            **data.model_dump(),
            "datasets": (first.datasets[0], MatchingDataset.model_validate(raw)),
        }
    )
    assert plan_update(previous, latest).document_ids == ("a-doc", "b-doc")


def test_structured_fact_change_marks_reviewed_evidence_stale_without_demoting():
    data, links = reviewed_family()
    previous = build_graph(data)
    latest = corrected(data, "age")
    plan = plan_update(previous, latest)
    update = reassess(previous, latest, contexts(latest, plan))
    parents = [
        r
        for e in update.snapshot.edges
        for r in e.assertions
        if r.relation_id in {link.id for link in links}
    ]
    assert len(parents) == 2 and all(r.status == "confirmed" and not r.current for r in parents)
    assert all(r.reviewed_revision_id == r.relation_id for r in parents)


def test_changed_c02_configuration_reanalyzes_but_repeated_config_is_noop():
    from genealogy_matching.relationships import InferenceConfig

    data = synthetic(4)
    previous = build_graph(data)
    latest = corrected(data)
    plan = plan_update(previous, latest)
    first = reassess(previous, latest, contexts(latest, plan))
    config = InferenceConfig(publication_threshold=40)
    next_plan = plan_update(first.snapshot, latest, config=config)
    assert next_plan.action == "reanalyze_scope"
    second = reassess(first.snapshot, latest, contexts(latest, next_plan), config=config)
    assert second.applied
    assert not reassess(second.snapshot, latest, (), config=config).applied


def test_immutable_source_version_and_overlapping_contexts_are_rejected():
    data = synthetic(4)
    previous = build_graph(data)
    ds = data.datasets[0]
    v = ds.inputs[0]
    text = v.text + "\nNew OCR text"
    changed = MatchingDataset.model_validate(
        {
            **ds.model_dump(),
            "inputs": (
                v.model_copy(
                    update={"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}
                ),
            ),
        }
    )
    with pytest.raises(ValueError, match="Immutable source version"):
        plan_update(previous, GraphInput(**{**data.model_dump(), "datasets": (changed,)}))
    latest = corrected(data)
    plan = plan_update(previous, latest)
    ctx = contexts(latest, plan)[0]
    with pytest.raises(ValueError, match="overlapping"):
        reassess(previous, latest, (ctx, ctx))


def test_rejected_sibling_is_never_replaced_by_automatic_candidate():
    data, links = reviewed_family()
    previous = build_graph(data)
    latest = GraphInput(
        **{
            **data.model_dump(),
            "relations": tuple(
                r.model_copy(update={"status": "rejected"})
                if r.relationship.kind == "sibling"
                else r
                for r in data.relations
            ),
        }
    )
    plan = plan_update(previous, latest)
    update = reassess(previous, latest, contexts(latest, plan, links))
    assert any(r.relationship.kind == "sibling" for r in update.automatic_candidates)
    assert not any(e.relationship.kind == "sibling" for e in update.snapshot.projection())
    assert any(
        r.status == "rejected"
        for e in update.snapshot.edges
        for r in e.assertions
        if r.relationship.kind == "sibling"
    )


def test_source_correction_invalidating_match_expands_previously_joined_branches():
    from genealogy_matching.graph import IdentityDecision, dataset_fingerprint

    source = []
    for prefix in ("a", "b", "c"):
        item = synthetic(3, prefix=prefix)
        ds = MatchingDataset.model_validate({**item.datasets[0].model_dump(), "identities": ()})
        source.append(GraphInput(**{**item.model_dump(), "datasets": (ds,)}))
    data = combine(*source)
    decision = IdentityDecision(
        proposal_id="match-ab",
        revision_id="mr",
        decision_id="md",
        left="a-m0",
        right="b-m0",
        status="confirmed",
        current=True,
        input_fingerprints=(
            dataset_fingerprint(data.datasets[0]),
            dataset_fingerprint(data.datasets[1]),
        ),
    )
    data = GraphInput(**{**data.model_dump(), "identities": (decision,)})
    previous = build_graph(data)
    latest = corrected(data, "name")
    plan = plan_update(previous, latest)
    assert plan.document_ids == ("a-doc", "b-doc")
    assert "identity:match-ab" in plan.changed_ids
    assert any("FAMILY_SCOPE_EXPANDED" in item for item in plan.diagnostics)


def test_c02_config_change_creates_distinct_local_revision_and_keeps_previous():
    from genealogy_matching.relationships import InferenceConfig

    data, links = reviewed_family()
    previous = build_graph(data)
    wedding = ConfirmedKinship(
        id="wedding-config",
        subject_id="s-m1",
        object_id="s-m2",
        relationship=RelationshipSpec(kind="spouse", event_id="marriage-config"),
        source_refs=links[0].source_refs,
        confirmation=links[0].confirmation,
    )
    latest = GraphInput(
        **{
            **data.model_dump(),
            "relations": (*data.relations, from_confirmed_kinship(wedding, data.datasets[0])),
        }
    )
    plan = plan_update(previous, latest)
    first = reassess(previous, latest, contexts(latest, plan, (*links, wedding)))
    config = InferenceConfig(shared_parent_weight=80)
    plan = plan_update(first.snapshot, latest, config=config)
    second = reassess(
        first.snapshot, latest, contexts(latest, plan, (*links, wedding)), config=config
    )
    old = next(r for r in first.automatic_candidates if r.relationship.kind == "sibling")
    new = next(r for r in second.automatic_candidates if r.relationship.kind == "sibling")
    assert new.revision_id != old.revision_id
    assert second.previous == first.snapshot


def test_obsolete_registry_identity_in_context_is_rejected():
    data = synthetic(4)
    previous = build_graph(data)
    latest = corrected(data)
    plan = plan_update(previous, latest)
    current = contexts(latest, plan)[0]
    raw = current.dataset.model_dump()
    raw["identities"] = tuple(
        group.model_copy(update={"person_id": "obsolete-person"})
        if group.id == "s-identity0"
        else group
        for group in current.dataset.identities
    )
    wrong = build_context(MatchingDataset.model_validate(raw))
    with pytest.raises(ValueError, match="current source decisions"):
        reassess(previous, latest, (wrong,))
