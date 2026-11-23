"""Offline C-03.5 behavior against real C-01/C-02 models (no graph inference)."""

import hashlib

import pytest
from genealogy_matching.models import (
    EvidenceSpan,
    Fact,
    MatchingDataset,
    Mention,
    NameParts,
    SourceRef,
    TextVersion,
    UncertainValue,
)
from genealogy_matching.relationships.models import ProvenanceRef
from genealogy_search import (
    CombinedConfig,
    CombinedQuery,
    DateCriterion,
    KinshipCriterion,
    NameCriterion,
    PlaceAlias,
    PlaceCriterion,
    ReadRelationship,
    SearchBudgetExceeded,
    SourceCriterion,
    StaleSearchCursor,
    TextCriterion,
    combined_search,
    from_dataset,
)
from genealogy_search.combined import date_interval
from genealogy_search.combined_postgres import combined_candidate_sql


def page(label="one", names=("Петров Иван Иванович",), facts=()):
    text = ". ".join(names) + ". Объявление в селе."
    v = TextVersion(
        id="text-" + label,
        document_id="doc-" + label,
        page_id="page-" + label,
        source_id="source-" + label,
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
    )
    mentions = []
    spans = []
    for i, name in enumerate(names):
        mid = f"m-{label}-{i}"
        start = text.index(name)
        ref = SourceRef(
            source_id=v.source_id, document_id=v.document_id, page_id=v.page_id, quote=name
        )
        mentions.append(
            Mention(
                id=mid,
                name=UncertainValue(value=name, original=name, precision="exact"),
                original_text=name,
                parts=NameParts(
                    **dict(zip(("surname", "given_name", "patronymic"), name.split(), strict=True))
                ),
                source_refs=(ref,),
                input_version_ids=(v.id,),
            )
        )
        spans.append(
            EvidenceSpan(entity_id=mid, input_version_id=v.id, start=start, end=start + len(name))
        )
    assertions = []
    for i, raw in enumerate(facts):
        spec = dict(raw)
        subject = spec.pop("subject", 0)
        mid = mentions[subject].id
        assertions.append(
            Fact(
                id=f"f-{label}-{i}",
                subject_id=mid,
                source_refs=mentions[subject].source_refs,
                depends_on_ids=(mid, v.id),
                basis="Синтетический источник",
                **spec,
            )
        )
    ds = MatchingDataset(
        inputs=(v,), mentions=tuple(mentions), spans=tuple(spans), facts=tuple(assertions)
    )
    return from_dataset(ds, current=True, document_type="metric_book")


def fact(predicate, value=None, precision="exact", **kw):
    return dict(predicate=predicate, value=dict(value=value, precision=precision), **kw)


def date(semantic="birth", value="1860", precision="exact", requirement="preferred", **kw):
    return DateCriterion(
        semantic=semantic,
        date=dict(value=value, precision=precision, **kw),
        requirement=requirement,
    )


def edge(
    p, kind="parent", subject=0, target=1, status="confirmed", label="edge", current=True, **kw
):
    v = p.text_version
    return ReadRelationship(
        id=label,
        subject_id=p.dataset.mentions[subject].id,
        object_id=p.dataset.mentions[target].id,
        relationship=dict(kind=kind, **kw),
        status=status,
        current=current,
        revision_id="rev-" + label,
        decision_id="decision-" + label if status == "confirmed" else None,
        source_refs=(
            ProvenanceRef(
                source_id=v.source_id,
                document_id=v.document_id,
                page_id=v.page_id,
                input_version_id=v.id,
                text_sha256=v.sha256,
                quote=v.text,
            ),
        ),
    )


def named(**kw):
    return CombinedQuery(name=NameCriterion(surname="Петров"), **kw)


def first(p, q=None, **kwargs):
    return combined_search([p], q or named(), **kwargs).items[0]


@pytest.mark.parametrize(
    "value,precision,matched",
    [
        ("1860", "exact", True),
        ("1862", "approximate", True),
        ("1864", "approximate", False),
        (None, "unknown", False),
    ],
)
def test_approximate_dates_and_unknown(value, precision, matched):
    p = page(facts=[fact("birth_date", value, precision)])
    hit = first(p, named(dates=(date(),)))
    assert bool([f for f in hit.relevance.positives if f.criterion.startswith("Дата")]) == matched
    if precision == "unknown":
        assert hit.relevance.missing and not hit.relevance.negatives
    elif not matched:
        assert hit.relevance.negatives


@pytest.mark.parametrize("semantic", ["birth", "death", "document", "event"])
def test_date_semantics_not_interchangeable(semantic):
    p = page(facts=[fact(semantic + "_date", "1860")])
    for wanted in ("birth", "death", "document", "event"):
        result = combined_search([p], named(dates=(date(wanted, requirement="required"),)))
        assert bool(result.items) == (semantic == wanted)


def test_ranges_years_unknown_and_incomparable_calendars():
    p = page(facts=[fact("birth_date", "1860-06-02")])
    assert first(p, named(dates=(date(),))).relevance.score == 56
    assert (
        first(
            p, named(dates=(date(value=None, precision="range", earliest="1859", latest="1861"),))
        ).relevance.score
        == 56
    )
    no = page("none")
    soft = first(no, named(dates=(date(),)))
    assert soft.relevance.missing and not soft.relevance.negatives
    assert not combined_search([no], named(dates=(date(requirement="required"),))).items
    assert first(no, named(dates=(date(value=None, precision="unknown", requirement="required"),)))
    assert not combined_search(
        [p], named(dates=(date(value=None, precision="unknown", requirement="required"),))
    ).items
    p = page(facts=[fact("birth_date", "1860", calendar="julian")])
    h = first(p, named(dates=(date(calendar="gregorian"),)))
    assert h.relevance.missing and not h.relevance.negatives
    assert date_interval(date(value="1860-02", precision="exact").date, 3)[1] == (1860, 2, 29)
    with pytest.raises(ValueError):
        date(value="неразборчиво")


def test_conflicting_alternatives_deduplicated_scoring_keep_all_facts():
    p = page(
        facts=[fact("birth_date", "1860"), fact("birth_date", "1870"), fact("birth_date", "1860")]
    )
    q = named(dates=(date(requirement="required"),))
    hit = first(p, q)
    assert hit.relevance.score == 48 and hit.relevance.positives and hit.relevance.negatives
    assert len(hit.facts) == 3
    assert not combined_search([p], q.model_copy(update={"conflict_policy": "reject"})).items
    assert first(p, named(dates=(date(), date()))).relevance.score == hit.relevance.score
    p2 = page(facts=[fact("birth_date", "1860"), fact("birth_date", "1870")])
    assert first(p2, q).relevance.score == hit.relevance.score


def test_historical_places_explicit_direct_alias_no_transitive_closure():
    p = page(facts=[fact("birth_place", "Симбирскъ")])
    query = named(places=(PlaceCriterion(semantic="birth", value="Ульяновск"),))
    h = first(p, query)
    assert h.relevance.negatives
    alias = PlaceAlias(
        left="Симбирск", right="Ульяновск", basis="Проверенное соответствие, fixture"
    )
    cfg = CombinedConfig(
        place_aliases=(alias, PlaceAlias(left="Ульяновск", right="Город X", basis="fixture"))
    )
    assert first(p, query, config=cfg).relevance.score == 48
    assert (
        first(
            p, named(places=(PlaceCriterion(semantic="birth", value="симбирск"),))
        ).relevance.score
        == 50
    )
    h = first(p, named(places=(PlaceCriterion(semantic="birth", value="Город X"),)), config=cfg)
    assert h.relevance.negatives
    assert first(
        p, named(places=(PlaceCriterion(semantic="death", value="Симбирск"),))
    ).relevance.missing


@pytest.mark.parametrize("semantic", ["birth", "residence", "death", "event", "document"])
def test_places_remain_role_scoped(semantic):
    p = page(facts=[fact(semantic + "_place", "Москва")])
    for wanted in ("birth", "residence", "death", "event", "document"):
        q = named(places=(PlaceCriterion(semantic=wanted, value="Москва", requirement="required"),))
        assert bool(combined_search([p], q).items) == (semantic == wanted)


def family():
    return page(
        names=(
            "Петров Иван Иванович",
            "Сидорова Анна Петровна",
            "Смирнова Мария Сергеевна",
            "Петров Петр Иванович",
            "Петров Павел Иванович",
            "Орлов Алексей Иванович",
        )
    )


@pytest.mark.parametrize("status", ["confirmed", "proposed", "rejected"])
def test_review_status_and_explicit_uncertain_proposals(status):
    p = family()
    e = edge(p, status=status)
    c = KinshipCriterion(role="child", mention_id=p.dataset.mentions[1].id)
    q = named(relatives=(c,))
    h = next(
        h
        for h in combined_search([p], q, relationships=(e,)).items
        if h.evidence.mention_id == e.subject_id
    )
    assert bool([f for f in h.relevance.positives if f.criterion.startswith("Родственник")]) == (
        status == "confirmed"
    )
    q = q.model_copy(update={"include_proposed_relationships": True})
    h = next(
        h
        for h in combined_search([p], q, relationships=(e,)).items
        if h.evidence.mention_id == e.subject_id
    )
    uncertain = [f for f in h.relevance.uncertain if f.criterion.startswith("Родственник")]
    assert bool(uncertain) == (status == "proposed")
    assert not uncertain or uncertain[0].impact == 3
    strict = q.model_copy(update={"relatives": (c.model_copy(update={"requirement": "required"}),)})
    assert bool(combined_search([p], strict, relationships=(e,)).items) == (status == "confirmed")


def test_marriages_children_siblings_and_adoption_are_independent():
    p = family()
    edges = (
        edge(p, "spouse", 0, 1, label="marriage1", event_id="wedding1"),
        edge(p, "spouse", 0, 2, label="marriage2", event_id="wedding2"),
        edge(p, "parent", 0, 3, label="father1", parentage="biological"),
        edge(p, "parent", 1, 3, label="mother1", parentage="biological"),
        edge(p, "parent", 0, 4, label="father2", parentage="biological"),
        edge(p, "parent", 2, 4, label="mother2", parentage="biological"),
        edge(p, "adoptive_parent", 0, 5, label="adoption", adoption_basis="explicit_adoption"),
        edge(p, "sibling", 3, 4, label="siblings"),
    )

    def mid(i):
        return p.dataset.mentions[i].id

    def find(role, known, name="Петров", parentage="unknown"):
        q = CombinedQuery(
            name=NameCriterion(surname=name),
            relatives=(
                KinshipCriterion(
                    role=role, mention_id=mid(known), requirement="required", parentage=parentage
                ),
            ),
        )
        return {h.evidence.mention_id for h in combined_search([p], q, relationships=edges).items}

    assert find("spouse", 1) == {mid(0)} and find("spouse", 2) == {mid(0)}
    assert find("parent", 0) == {mid(3), mid(4)}
    assert find("parent", 1) == {mid(3)} and find("parent", 2) == {mid(4)}
    assert find("child", 3) == {mid(0)}
    assert find("adoptive_parent", 0, "Орлов") == {mid(5)}
    assert not find("parent", 0, "Орлов", parentage="biological")
    assert find("adoptive_child", 5) == {mid(0)}
    assert find("sibling", 3) == {mid(4)}
    assert not find("sibling", 5)
    before = p.model_dump_json()
    combined_search([p], named(), relationships=edges)
    assert p.model_dump_json() == before


def test_stale_confirmed_does_not_prove_a_relative_and_duplicate_edges_do_not_boost():
    p = family()
    criterion = KinshipCriterion(
        role="child", mention_id=p.dataset.mentions[1].id, requirement="required"
    )
    assert not combined_search(
        [p], named(relatives=(criterion,)), relationships=(edge(p, current=False),)
    ).items
    a = edge(p)
    b = a.model_copy(
        update={
            "id": "duplicate",
            "revision_id": "duplicate-rev",
            "decision_id": "duplicate-decision",
        }
    )
    one = first(p, named(relatives=(criterion,)), relationships=(a,))
    two = first(p, named(relatives=(criterion,)), relationships=(a, b))
    assert one.relevance.score == two.relevance.score == 52


def test_same_place_homonyms_and_sources_stay_separate_with_stable_ranking():
    a = page("a", facts=[fact("birth_place", "Москва")])
    b = page("b", facts=[fact("birth_place", "Москва")])
    q = named(places=(PlaceCriterion(semantic="birth", value="Москва"),), limit=1)
    first_page = combined_search([b, a], q)
    assert first_page.items[0].evidence.page_id == "page-a"
    second = combined_search([a, b], q, cursor=first_page.next_cursor)
    assert second.items[0].evidence.page_id == "page-b" and second.next_cursor is None
    assert combined_search([a, b], q).model_dump_json() == first_page.model_dump_json()
    with pytest.raises(StaleSearchCursor):
        combined_search([a, b], q.model_copy(update={"places": ()}), cursor=first_page.next_cursor)
    with pytest.raises(StaleSearchCursor):
        combined_search(
            [a, b], q, CombinedConfig(approximate_years=4), cursor=first_page.next_cursor
        )
    assert len(combined_search([a, a, b], q, CombinedConfig(candidate_budget=3)).items) == 1


def test_preference_does_not_filter_candidates_and_text_is_indirect():
    a = page("a")
    b = page("b", names=("Сидоров Петр Иванович",))
    q = CombinedQuery(
        name=NameCriterion(surname="Петров", requirement="preferred"),
        text=TextCriterion(text="объявление"),
    )
    result = combined_search([b, a], q)
    assert len(result.items) == 2 and result.items[0].evidence.page_id == "page-a"
    assert result.items[1].relevance.negatives
    assert any("Текст" in f.criterion for f in result.items[0].relevance.uncertain)
    assert first(
        a, named(text=TextCriterion(text="несуществующий", requirement="preferred"))
    ).relevance.negatives
    assert not combined_search([a], named(text=TextCriterion(text="несуществующий"))).items


def test_sources_required_or_preferred_and_archive_normalization():
    p = page()
    q = named(
        sources=(SourceCriterion(field="document_id", value="missing", requirement="preferred"),)
    )
    assert first(p, q).relevance.negatives
    assert not combined_search(
        [p], named(sources=(SourceCriterion(field="document_id", value="missing"),))
    ).items
    assert (
        first(
            p, named(sources=(SourceCriterion(field="document_type", value="metric_book"),))
        ).relevance.score
        == 43
    )
    assert first(
        p,
        named(
            sources=(
                SourceCriterion(
                    field="archive", archive_key="fond", value="Фонд 1", requirement="preferred"
                ),
            )
        ),
    ).relevance.missing


def test_historical_normalized_fuzzy_and_alternative_names():
    exact = first(page())
    historical = first(page(names=("Петровъ Иванъ Ивановичъ",)))
    fuzzy = first(
        page(names=("Петпов Иван Иванович",)),
        CombinedQuery(name=NameCriterion(surname="Петров", matching_mode="fuzzy")),
    )
    assert exact.relevance.score > historical.relevance.score > fuzzy.relevance.score
    assert (
        first(
            page(),
            CombinedQuery(name=NameCriterion(surname="Сидоров", alternative_spellings=("Петров",))),
        ).relevance.score
        > 0
    )


def test_budgets_fail_explicitly_and_partial_candidate_analysis_is_labelled(monkeypatch):
    p = family()
    result = combined_search([p], named(), CombinedConfig(hit_budget=1))
    assert result.truncated and result.analyzed_candidates == 1 and result.truncation_reasons
    with pytest.raises(SearchBudgetExceeded):
        combined_search([p], named(), CombinedConfig(input_byte_budget=1000))
    with pytest.raises(SearchBudgetExceeded):
        combined_search([p, p], named(), CombinedConfig(candidate_budget=1))
    with pytest.raises(SearchBudgetExceeded):
        combined_search(
            [p],
            named(),
            CombinedConfig(relationship_budget=1),
            relationships=(edge(p, label="a"), edge(p, label="b")),
        )
    import genealogy_search.combined as module

    readings = iter([0.0])
    monkeypatch.setattr(module, "monotonic", lambda: next(readings, 20.0))
    with pytest.raises(SearchBudgetExceeded, match="времени"):
        combined_search([p], named())


def test_response_budget_pages_without_loss():
    p = family()
    q = CombinedQuery(text=TextCriterion(text="объявление"), limit=100)
    cfg = CombinedConfig(response_byte_budget=14000)
    cursor = None
    ids = []
    for _ in range(10):
        result = combined_search([p], q, cfg, cursor=cursor)
        assert len(result.model_dump_json().encode()) <= cfg.response_byte_budget
        ids.extend(h.evidence.mention_id for h in result.items)
        cursor = result.next_cursor
        if not cursor:
            break
    assert len(set(ids)) == len(ids) == 6 and cursor is None


@pytest.mark.parametrize(
    "q",
    [
        named(),
        CombinedQuery(text=TextCriterion(text="Петров '); DROP TABLE x;--")),
        CombinedQuery(dates=(date(),)),
        CombinedQuery(name=NameCriterion(surname="Петров", requirement="preferred")),
    ],
)
def test_sql_is_bounded_and_parameterized(q):
    sql, params = combined_candidate_sql(q, CombinedConfig(candidate_budget=7))
    assert "LIMIT :take" in sql and params["take"] == 8
    assert "DROP TABLE" not in sql and "Петров" not in sql
    assert "relation_proposals" not in sql and "LIKE" not in sql
    if q.name and q.name.requirement == "preferred":
        assert "search_vector" not in sql


def test_required_source_sql_only_binds_values():
    q = named(sources=(SourceCriterion(field="source_id", value="x');drop"),))
    sql, params = combined_candidate_sql(q, CombinedConfig())
    assert "drop" not in sql and params["source_value_0"] == "x');drop"
    assert "p.source_id = :source_value_0" in sql


def test_unknown_filter_is_not_positive_evidence_and_calendar_remains_unknown():
    p = page()
    h = first(p, named(dates=(date(value=None, precision="unknown", requirement="required"),)))
    assert h.relevance.score == 40
    assert any(f.criterion.startswith("Дата") for f in h.relevance.missing)
    assert not any(f.criterion.startswith("Дата") for f in h.relevance.positives)
    p = page(facts=[fact("birth_date", "1860")])
    h = first(p, named(dates=(date(calendar="gregorian"),)))
    assert h.relevance.missing and not h.relevance.negatives


def test_generator_candidate_and_relationship_budgets_stop_reading():
    p = page()

    def candidates():
        yield p
        yield p
        pytest.fail("Must not consume an unbounded page iterable")

    with pytest.raises(SearchBudgetExceeded):
        combined_search(candidates(), named(), CombinedConfig(candidate_budget=1))
    f = family()

    def relationships():
        yield edge(f, label="one")
        yield edge(f, label="two")
        pytest.fail("Must not consume an unbounded relationship iterable")

    with pytest.raises(SearchBudgetExceeded):
        combined_search(
            [f], named(), CombinedConfig(relationship_budget=1), relationships=relationships()
        )


def test_reads_existing_c02_confirmed_assertion_without_invented_decision_ids():
    from genealogy_matching.relationships import ConfirmedKinship
    from genealogy_search import with_confirmed_links

    p = family()
    e = edge(p)
    link = ConfirmedKinship(
        id="confirmed-link",
        subject_id=e.subject_id,
        object_id=e.object_id,
        relationship=e.relationship,
        source_refs=e.source_refs,
        confirmation={
            "researcher_id": "researcher",
            "confirmed_at": "2026-11-22T12:00:00+00:00",
            "basis": "Existing C-02 research decision",
        },
    )
    p = with_confirmed_links(p, (link,))
    q = named(
        relatives=(KinshipCriterion(role="child", mention_id=e.object_id, requirement="required"),)
    )
    hit = first(p, q)
    assert hit.relationships[0].confirmation == link.confirmation
    assert hit.relationships[0].decision_id is None and hit.relationships[0].revision_id is None


def test_explicit_contradiction_of_unrequested_predicate_remains_visible():
    p = page(
        facts=[
            fact("occupation", "учитель"),
            fact("occupation", "солдат", contradicts_ids=("f-one-0",)),
        ]
    )
    hit = first(p)
    assert len(hit.facts) == 2
    assert any("f-one-0" in f.evidence_ids for f in hit.relevance.negatives)
    assert hit.relevance.score == 40


def test_c02_scope_uses_actual_name_candidates_and_hit_budget():
    from genealogy_search.combined import Deadline, candidate_mention_ids

    p = family()
    cfg = CombinedConfig(hit_budget=1)
    q = CombinedQuery(
        name=NameCriterion(surname="Орлов"),
        relatives=(KinshipCriterion(role="parent", mention_id="known"),),
    )
    assert candidate_mention_ids([p], q, cfg, Deadline(cfg)) == {p.dataset.mentions[5].id}
    q = CombinedQuery(text=TextCriterion(text="объявление"), relatives=q.relatives)
    assert len(candidate_mention_ids([p], q, cfg, Deadline(cfg))) == 1
