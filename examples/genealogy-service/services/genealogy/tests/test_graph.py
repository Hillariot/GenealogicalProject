"""C-01/C-02/C-03 integration on real library contracts; network prohibited."""

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from genealogy_matching.graph import (
    GraphInput,
    GraphRelation,
    GraphSnapshot,
    IdentityDecision,
    build_graph,
    dataset_fingerprint,
    validate_graph,
)
from genealogy_matching.graph.adapters import (
    from_confirmed_kinship,
    from_match_detail,
    from_proposal,
    from_relation_read,
    from_search_result,
)
from genealogy_matching.models import (
    ConfirmedIdentity,
    MatchingDataset,
    Mention,
    ResearcherConfirmation,
    SourceRef,
    TextVersion,
    UncertainValue,
)
from genealogy_matching.relationships.context import build_context
from genealogy_matching.relationships.inference_models import ConfirmedKinship
from genealogy_matching.relationships.models import ProvenanceRef, RelationshipSpec


def data():
    text = "Иван Иванов. Иван Иванов. Анна Иванова. Павел Иванов."
    version = TextVersion(
        id="v1",
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        document_id="doc",
        page_id="page",
        source_id="src",
    )
    ref = SourceRef(source_id="src", document_id="doc", page_id="page", quote=text)
    mentions = tuple(
        Mention(
            id=m,
            name=UncertainValue(value=name, precision="exact"),
            original_text=name,
            source_refs=(ref,),
            input_version_ids=(version.id,),
        )
        for m, name in zip(
            ("a", "b", "c", "d"),
            ("Иван Иванов", "Иван Иванов", "Анна Иванова", "Павел Иванов"),
            strict=True,
        )
    )
    return MatchingDataset(
        inputs=(version,), mentions=mentions, extraction_version_id="e1", artifact_sha256="a" * 64
    )


def ref(dataset):
    v = dataset.inputs[0]
    return ProvenanceRef(
        source_id=v.source_id,
        document_id=v.document_id,
        page_id=v.page_id,
        input_version_id=v.id,
        text_sha256=v.sha256,
        quote=v.text,
        extraction_version_id=dataset.extraction_version_id,
        artifact_sha256=dataset.artifact_sha256,
    )


def relation(dataset, kind="parent", a="a", b="c", rid="r1", status="proposed", score=60, **spec):
    return GraphRelation(
        relation_id=rid,
        revision_id=rid + "-v1",
        subject_id=a,
        object_id=b,
        relationship=RelationshipSpec(kind=kind, **spec),
        status=status,
        confidence_percent=score,
        current=True,
        source_refs=(ref(dataset),),
    )


def identity(dataset, a="a", b="b", status="confirmed", pid="match"):
    return IdentityDecision(
        proposal_id=pid,
        revision_id=pid + "-v1",
        decision_id=pid + "-decision",
        left=a,
        right=b,
        status=status,
        current=True,
        input_fingerprints=(dataset_fingerprint(dataset),),
    )


def graph(dataset=None, relations=(), identities=(), **kw):
    return build_graph(
        GraphInput(
            datasets=(dataset or data(),),
            relations=relations,
            identities=identities,
            source_revision="source-1",
            **kw,
        )
    )


@pytest.mark.parametrize("kind", ["parent", "adoptive_parent", "spouse", "sibling"])
def test_kinds_directions_and_roundtrip(kind):
    dataset = data()
    g = graph(dataset, (relation(dataset, kind),))
    assert len(g.edges) == 1
    assert g.edges[0].direction == {
        "parent": "parent_to_child",
        "adoptive_parent": "adoptive_parent_to_child",
    }.get(kind, "symmetric")
    assert GraphSnapshot.model_validate_json(g.model_dump_json()) == g
    assert len(g.connections("mention:a")) == 1
    assert g.sources[0].artifact_sha256 == "a" * 64


@pytest.mark.parametrize(
    "status,score,count",
    [("proposed", 1, 0), ("proposed", 60, 1), ("confirmed", 1, 1), ("rejected", 99, 0)],
)
@pytest.mark.parametrize("current", [True, False])
def test_status_freshness_policy(status, score, count, current):
    dataset = data()
    r = relation(dataset, status=status, score=score).model_copy(update={"current": current})
    g = graph(dataset, (r,))
    assert len(g.projection()) == (count if current else 0)
    assert len(g.projection(include_stale=True)) == count
    assert len(g.projection(audit=True)) == 1
    assert len(g.projection(include_stale=True, include_weak=True)) == (status != "rejected")


def test_symmetric_dedup_and_multiple_marriages_children():
    dataset = data()
    rs = (
        relation(dataset, "spouse", "a", "c", rid="r1", event_id="wedding1"),
        relation(dataset, "spouse", "c", "a", rid="r2", event_id="wedding1"),
        relation(dataset, "spouse", "a", "c", rid="r3", event_id="wedding2"),
        relation(dataset, "spouse", "a", "d", rid="r4"),
        relation(dataset, "parent", "a", "b", rid="r5"),
    )
    g = graph(dataset, rs)
    assert len(g.edges) == 4
    assert sorted(len(e.assertions) for e in g.edges) == [1, 1, 1, 2]
    assert len([e for e in g.edges if e.relationship.kind == "parent"]) == 1


def test_identity_score_and_same_names_never_merge():
    dataset = data()
    assert len(graph(dataset).nodes) == 4
    assert len(graph(dataset, identities=(identity(dataset, status="rejected"),)).nodes) == 4
    assert len(graph(dataset, identities=(identity(dataset),)).nodes) == 3
    node = next(
        n for n in graph(dataset, identities=(identity(dataset),)).nodes if len(n.mention_ids) == 2
    )
    assert node.person_id is None and node.identity_kind == "confirmed_mention_group"
    assert node.mention_ids == ("a", "b") and len(node.records) == 2


def test_transitive_conflict_quarantines_component():
    dataset = data()
    ids = (identity(dataset), identity(dataset, "b", "c", pid="bc"))
    assert len(graph(dataset, identities=ids).nodes) == 2
    g = graph(dataset, identities=(*ids, identity(dataset, "a", "c", status="rejected", pid="ac")))
    assert len(g.nodes) == 4
    assert any(w.startswith("IDENTITY_CONFLICT") for w in g.diagnostics)


@pytest.mark.parametrize("change", [{"current": False}, {"input_fingerprints": ("b" * 64,)}])
def test_stale_identity_does_not_merge(change):
    dataset = data()
    d = identity(dataset).model_copy(update=change)
    assert len(graph(dataset, identities=(d,)).nodes) == 4


def test_family_validator_after_identity_projection():
    dataset = data()
    g = graph(dataset, (relation(dataset, a="a", b="b"),), identities=(identity(dataset),))
    assert "SELF_RELATIONSHIP" in g.edges[0].conflicts
    assert "PARENT_CYCLE" in {c.code for c in validate_graph(g)}
    cycle = (relation(dataset, a="a", b="c"), relation(dataset, a="c", b="a", rid="r2"))
    assert "PARENT_CYCLE" in {c.code for c in validate_graph(graph(dataset, cycle))}


def test_deterministic_and_inputs_unchanged():
    dataset = data()
    original = dataset.model_dump_json()
    rs = (relation(dataset), relation(dataset, "spouse", rid="r2"))
    first = graph(dataset, rs)
    shuffled = MatchingDataset.model_validate(
        {**dataset.model_dump(), "mentions": tuple(reversed(dataset.mentions))}
    )
    assert graph(shuffled, tuple(reversed(rs))) == first
    assert dataset.model_dump_json() == original
    assert graph(dataset, rs).snapshot_id == first.snapshot_id


def test_real_confirmed_identity_only_uses_registry_id_when_explicit():
    dataset = data()
    confirmation = ResearcherConfirmation(
        researcher_id="researcher", confirmed_at=datetime(2026, 1, 1, tzinfo=UTC), basis="review"
    )
    dataset = MatchingDataset.model_validate(
        {
            **dataset.model_dump(),
            "identities": (
                ConfirmedIdentity(
                    id="i1", person_id="real1", mention_ids=("a", "b"), confirmation=confirmation
                ),
            ),
        }
    )
    n = next(n for n in graph(dataset).nodes if n.person_id)
    assert n.key == "person:real1" and n.mention_ids == ("a", "b")


def test_relation_source_change_preserves_stale_history():
    dataset = data()
    r = relation(dataset)
    bad = r.model_copy(
        update={"source_refs": (ref(dataset).model_copy(update={"text_sha256": "b" * 64}),)}
    )
    g = graph(dataset, (bad,))
    assert not g.current and not g.projection()
    assert len(g.projection(audit=True)) == 1


def test_c02_existing_inference_and_confirmed_kinship():
    from genealogy_matching.relationships.inference import infer_relationships

    dataset = data()
    result = infer_relationships(build_context(dataset))
    for p in result.proposals:
        graph(dataset, (from_proposal(p, revision_id="revision"),))
    confirmation = ResearcherConfirmation(
        researcher_id="researcher", confirmed_at=datetime(2026, 1, 1, tzinfo=UTC), basis="review"
    )
    link = ConfirmedKinship(
        id="kinship",
        subject_id="a",
        object_id="c",
        relationship=RelationshipSpec(kind="parent"),
        source_refs=(ref(dataset),),
        confirmation=confirmation,
    )
    assert (
        graph(dataset, (from_confirmed_kinship(link, dataset),))
        .projection()[0]
        .assertions[0]
        .confidence_percent
        is None
    )


def detail(dataset):
    def card(mid):
        return dict(
            mention_id=mid,
            current=True,
            extraction_version_id="e1",
            text_version_id="v1",
            document_id="doc",
            page_id="page",
        )

    return dict(
        id="match",
        status="confirmed",
        current=True,
        revision_id="revision1",
        history_offset=0,
        history_total=1,
        left=card("a"),
        right=card("b"),
        decisions=[dict(id="decision", action="confirm", revision_id="revision1")],
    )


def test_c01_actual_detail_contract_and_complete_history_gate():
    dataset = data()
    value = detail(dataset)
    d = from_match_detail(value, (dataset,))
    assert len(graph(dataset, identities=(d,)).nodes) == 3
    value["history_total"] = 2
    with pytest.raises(ValueError, match="Complete"):
        from_match_detail(value, (dataset,))
    value["history_total"] = 1
    value["revision_id"] = "revision2"
    assert not from_match_detail(value, (dataset,)).current


def test_c02_reviewed_semantics_survive_new_automatic_revision():
    dataset = data()
    value = dict(
        id="r",
        revision_id="new",
        reviewed_revision_id="old",
        source_endpoint="a",
        target_endpoint="c",
        status="confirmed",
        origin="manual",
        relationship=dict(kind="spouse"),
        reviewed_relationship=dict(kind="parent"),
        evidence_current=True,
        reviewed_evidence_current=True,
        source_refs=[],
        reviewed_source_refs=[ref(dataset).model_dump()],
        confidence_percent=90,
    )
    g = graph(dataset, (from_relation_read(value),))
    assert g.edges[0].relationship.kind == "parent"
    assert g.edges[0].assertions[0].reviewed_revision_id == "old"
    assert g.edges[0].assertions[0].confidence_percent is None


def search_input(dataset, *, ocr=False, current=True):
    from genealogy_search.engine import EvidenceAssembler
    from genealogy_search.models import Analysis, SearchCandidate, SearchPage, SearchResult

    page = SearchPage(
        text_version=dataset.inputs[0], dataset=None if ocr else dataset, current=current
    )
    candidate = SearchCandidate(
        input_version_id="v1", mention_id=None if ocr else "a", quote=dataset.inputs[0].text
    )
    hit = EvidenceAssembler().assemble(
        candidate, page, Analysis(score=100, explanations=("search relevance",))
    )
    result = SearchResult(items=(hit,), matched_in_pool=1, truncated=False, limit=20, offset=0)
    return page, result


@pytest.mark.parametrize("ocr", [True, False])
def test_c03_actual_search_contract_and_ocr_only(ocr):
    dataset = data()
    page, result = search_input(dataset, ocr=ocr)
    sources = SimpleNamespace(get=lambda _: page)
    snapshot = from_search_result(result, sources, source_revision="index1")
    g = build_graph(snapshot)
    assert len(g.nodes) == (0 if ocr else 4)
    assert g.evidence[0]["search_hit"]["analysis"]["score"] == 100
    assert all(n.person_id is None for n in g.nodes)


def test_c03_recheck_original_and_rebuild_after_changes():
    dataset = data()
    page, result = search_input(dataset)
    stale = page.model_copy(update={"current": False})
    g = build_graph(
        from_search_result(result, SimpleNamespace(get=lambda _: stale), source_revision="index2")
    )
    assert not g.current and all(not n.current for n in g.nodes)
    refreshed = build_graph(
        from_search_result(result, SimpleNamespace(get=lambda _: page), source_revision="index3")
    )
    assert refreshed.current and refreshed.snapshot_id != g.snapshot_id
    bad = result.model_copy(
        update={"items": (result.items[0].model_copy(update={"text_sha256": "f" * 64}),)}
    )
    with pytest.raises(ValueError, match="authoritative"):
        from_search_result(bad, SimpleNamespace(get=lambda _: page), source_revision="index4")


def test_c03_ocr_only_staleness_is_not_current_empty_graph():
    dataset = data()
    page, result = search_input(dataset, ocr=True, current=False)
    g = build_graph(
        from_search_result(result, SimpleNamespace(get=lambda _: page), source_revision="index")
    )
    assert not g.current and not g.nodes


def test_missing_duplicate_and_invalid_inputs_fail_closed():
    dataset = data()
    with pytest.raises(ValueError, match="Duplicate mention"):
        build_graph(GraphInput(datasets=(dataset, dataset), source_revision="x"))
    with pytest.raises(ValueError, match="missing mention"):
        graph(dataset, (relation(dataset, a="missing"),))
    with pytest.raises(ValueError, match="effective relation"):
        graph(dataset, (relation(dataset), relation(dataset)))


def test_confirmed_kinship_adapter_uses_existing_c02_validation():
    dataset = data()
    confirmation = ResearcherConfirmation(
        researcher_id="researcher", confirmed_at=datetime(2026, 1, 1, tzinfo=UTC), basis="review"
    )
    link = ConfirmedKinship(
        id="kinship",
        subject_id="a",
        object_id="c",
        relationship=RelationshipSpec(kind="parent"),
        source_refs=(ref(dataset),),
        confirmation=confirmation,
    )
    projected = from_confirmed_kinship(link, dataset)
    assert graph(dataset, (projected,)).projection()[0].assertions[0].confidence_percent is None
    broken = link.model_copy(
        update={"source_refs": (ref(dataset).model_copy(update={"text_sha256": "b" * 64}),)}
    )
    with pytest.raises(ValueError):
        from_confirmed_kinship(broken, dataset)


def test_proposal_adapter_keeps_actual_c02_evidence_and_direction():
    from genealogy_matching.relationships.models import Participant, RelationshipProposal

    dataset = data()
    proposal = RelationshipProposal(
        id="p1",
        subject=Participant(kind="mention", mention_id="a"),
        object=Participant(kind="mention", mention_id="c"),
        relationship=RelationshipSpec(kind="parent"),
        direction="parent_to_child",
        confidence_percent=5,
        positives=("source",),
        explanations=("weak",),
        source_refs=(ref(dataset),),
        evidence_ids=("evidence1",),
        input_version_ids=("v1",),
        context_sha256="c" * 64,
    )
    projected = from_proposal(proposal, revision_id="revision1")
    g = graph(dataset, (projected,))
    assert not g.projection()
    assert g.projection(include_weak=True)[0].assertions[0].evidence[0]["c02_proposal"][
        "evidence_ids"
    ] == ["evidence1"]
    with pytest.raises(ValueError, match="Reviewed"):
        from_proposal(proposal.model_copy(update={"status": "confirmed"}), revision_id="revision1")


def test_source_metadata_mismatch_and_missing_facts_are_stale():
    dataset = data()
    for change in ({"source_url": "https://invalid.example"}, {"fact_ids": ("missing",)}):
        r = relation(dataset).model_copy(
            update={"source_refs": (ref(dataset).model_copy(update=change),)}
        )
        assert not graph(dataset, (r,)).projection()


def test_family_with_half_siblings_and_adoption_creates_no_extra_facts():
    dataset = data()
    rs = (
        relation(dataset, "parent", "a", "c", rid="p1"),
        relation(dataset, "parent", "b", "c", rid="p2"),
        relation(dataset, "parent", "a", "d", rid="p3"),
        relation(dataset, "adoptive_parent", "b", "d", rid="p4"),
    )
    g = graph(dataset, rs)
    assert len(g.edges) == 4
    assert not any(e.relationship.kind == "sibling" for e in g.edges)
    assert not any(e.relationship.kind == "spouse" for e in g.edges)


def test_c03_actual_combined_output():
    from genealogy_matching.graph.adapters import from_combined_result
    from genealogy_search.combined import CombinedHit, CombinedResult, Relevance

    dataset = data()
    page, result = search_input(dataset)
    combined = CombinedResult(
        items=(
            CombinedHit(
                evidence=result.items[0],
                relevance=Relevance(score=100, configuration_sha256="a" * 64),
            ),
        ),
        next_cursor="next",
        examined_pages=1,
        analyzed_candidates=1,
        matched_in_pool=1,
        candidate_budget=100,
        truncated=False,
        truncation_reasons=(),
        configuration_sha256="a" * 64,
        pool_sha256="b" * 64,
    )
    g = build_graph(
        from_combined_result(
            combined, SimpleNamespace(get=lambda _: page), source_revision="combined1"
        )
    )
    assert len(g.nodes) == 4 and all(n.person_id is None for n in g.nodes)
    assert any(w.startswith("SEARCH_PARTIAL") for w in g.diagnostics)
    assert any("combined_result" in e for e in g.evidence)


@pytest.mark.parametrize("score,visible", [(34.999, False), (35, True), (35.001, True)])
def test_publication_threshold_matches_c02_inclusive_policy(score, visible):
    from genealogy_matching.graph import GraphConfig
    from genealogy_matching.relationships import InferenceConfig

    assert GraphConfig().publication_threshold == InferenceConfig().publication_threshold == 35
    dataset = data()
    assert bool(graph(dataset, (relation(dataset, score=score),)).projection()) is visible
