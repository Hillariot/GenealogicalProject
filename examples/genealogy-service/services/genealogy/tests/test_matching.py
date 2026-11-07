"""Synthetic, source-linked examples; no asserted historical ground truth."""

import hashlib

import pytest
from genealogy_matching import (
    CollectionCandidateSource,
    Fact,
    MatchingDataset,
    MatchingEngine,
    Mention,
    NameParts,
    NameVariant,
    ScoreConfig,
    SearchConfig,
    SearchResult,
    SourceRef,
    TextVersion,
    UncertainValue,
    compare_records,
    prepare_record,
)


def record(
    mid="q",
    name="Петров Иван Иванович",
    facts=(),
    *,
    parts=True,
    doc=None,
    aliases=(),
    precision="exact",
    calendar="unknown",
    text_extra="",
):
    doc = doc or "doc-" + mid
    text = name + " " + " ".join(str(x[1]) for x in facts) + " " + " ".join(aliases) + text_extra
    ref = SourceRef(source_id="src-" + doc, document_id=doc, page_id="page-" + doc, quote=text)
    version = TextVersion(
        id="text-" + mid,
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_id=ref.source_id,
        document_id=doc,
        page_id=ref.page_id,
    )
    tokens = name.split()
    mention = Mention(
        id=mid,
        name=UncertainValue(
            value=name or None, original=name, precision="exact" if name else "unknown"
        ),
        original_text=text,
        parts=NameParts(
            surname=tokens[0] if tokens else None,
            given_name=tokens[1] if len(tokens) > 1 else None,
            patronymic=tokens[2] if len(tokens) > 2 else None,
        )
        if parts
        else NameParts(),
        source_refs=(ref,),
        input_version_ids=(version.id,),
        alternative_names=tuple(
            NameVariant(original=a, kind="spelling", basis="Источник", source_refs=(ref,))
            for a in aliases
        ),
    )
    assertions = []
    for i, (predicate, value, *mode) in enumerate(facts):
        p = mode[0] if mode else precision
        v = (
            UncertainValue(precision=p, earliest=value[0], latest=value[1])
            if p == "range"
            else UncertainValue(value=value, precision=p)
        )
        assertions.append(
            Fact(
                id=f"fact-{mid}-{i}",
                subject_id=mid,
                predicate=predicate,
                value=v,
                source_refs=(ref,),
                basis="Прямой текст, не подтверждённая идентичность",
                depends_on_ids=(mid, version.id),
                calendar=calendar,
            )
        )
    ds = MatchingDataset(inputs=(version,), mentions=(mention,), facts=tuple(assertions))
    return prepare_record(ds, mid)


def codes(match):
    return {e.code for e in match.explanations}


def test_equal_names_are_only_proposals_and_inputs_unchanged():
    a, b = record(), record("b")
    before = a.model_dump_json(), b.model_dump_json()
    match = compare_records(a, b)
    assert match.score == 40 and match.status == "proposed"
    assert "INSUFFICIENT_EVIDENCE" in codes(match)
    assert (a.model_dump_json(), b.model_dump_json()) == before
    assert all(e.is_assumption for e in match.explanations)
    assert all(e.evidence for e in match.explanations)
    assert match.name_comparison.surname.kind == "exact"


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Петровъ Иванъ Ивановичъ", "NAME_FULL_ORTHOGRAPHIC"),
        ("Петр0в Иван Иванович", "NAME_SURNAME_FUZZY"),
        ("Петров Иоанн Иванович", "NAME_GIVEN_NAME_DICTIONARY"),
    ],
)
def test_historical_ocr_and_dictionary(name, expected):
    assert expected in codes(compare_records(record(), record("b", name)))
    source = CollectionCandidateSource([record("b", name)])
    assert MatchingEngine(source).search(record()).candidates[0].candidate_id == "b"


def test_ages_in_different_document_years_and_inconsistent_age():
    a = record(facts=(("document_date", "1880"), ("age", "30")))
    b = record("b", facts=(("document_date", "1890"), ("age", "40")))
    c = record("c", facts=(("document_date", "1890"), ("age", "10")))
    assert "AGE_CONSISTENT" in codes(compare_records(a, b))
    assert "AGE_CONFLICT" in codes(compare_records(a, c))
    assert compare_records(a, b).score > compare_records(a, c).score


def test_approximate_ranges_and_alternative_dates_preserved():
    a = record(facts=(("birth_date", "1850", "approximate"),))
    b = record("b", facts=(("birth_date", ("1852", "1855"), "range"),))
    assert "BIRTH_DATE_PERIOD_COMPATIBLE" in codes(compare_records(a, b))
    c = record("c", facts=(("birth_date", "1850"), ("birth_date", "1900")))
    result = compare_records(a, c)
    assert "BIRTH_DATE_PERIOD_COMPATIBLE" in codes(result) and "BIRTH_DATE_CONFLICT" in codes(
        result
    )
    assert len(c.record.birth_dates) == 2


def test_exact_conflicts_and_impossible_lifetime():
    a = record(facts=(("birth_date", "1850"), ("death_date", "1900")))
    b = record("b", facts=(("birth_date", "1950"),))
    result = compare_records(a, b)
    assert {"BIRTH_DATE_CONFLICT", "LIFETIME_CONFLICT"} <= codes(result)
    assert result.contradictions and result.score < 40


def test_calendar_day_differences_not_converted():
    a = record(facts=(("birth_date", "1850-01-01"),), calendar="julian")
    b = record("b", facts=(("birth_date", "1850-01-13"),), calendar="gregorian")
    assert "BIRTH_DATE_CONFLICT" not in codes(compare_records(a, b))


def test_geography_missing_migration_and_explicit_alias():
    a = record(facts=(("residence", "Симбирск"),))
    b = record("b", facts=(("residence", "Ульяновск"),))
    assert "LOCATION_DIFFERENT" in codes(compare_records(a, b))
    cfg = ScoreConfig(location_aliases=(("Симбирск", "Ульяновск"),))
    assert "LOCATION_MATCH" in codes(compare_records(a, b, config=cfg))
    assert not compare_records(a, record("c")).contradictions


def test_partial_and_empty_queries():
    b = record("b", "Петров Иван", parts=False)
    assert MatchingEngine(CollectionCandidateSource([b])).search(record()).candidates
    q = record(name="???", parts=False)
    engine = MatchingEngine(CollectionCandidateSource([b]))
    assert engine.search(q).checked_candidates == 0
    with pytest.raises(ValueError, match="uninformative"):
        engine.search(q, SearchConfig(empty_query="error"))
    assert "NAME_PATRONYMIC_INSUFFICIENT" in codes(compare_records(record(), b))


def test_relatives_are_literal_weak_evidence_and_not_double_counted():
    a = record(facts=(("father", "Иван Петров"), ("father", "Иван Петрович")))
    b = record("b", facts=(("father", "Иван Петров"), ("father", "Иван Петров")))
    match = compare_records(a, b)
    assert sum(e.impact for e in match.explanations if e.code == "RELATIVE_MATCH") == 5
    assert "RELATIVE_MATCH" in codes(match)
    assert all(e.is_assumption for e in match.explanations if e.code == "RELATIVE_MATCH")


def test_duplicate_facts_and_source_copies_cannot_boost_score():
    q = record(facts=(("birth_date", "1850"),))
    one = record("b", facts=(("birth_date", "1850"),), doc="same")
    two = record("c", facts=(("birth_date", "1850"), ("birth_date", "1850")), doc="same")
    assert compare_records(q, one).score == compare_records(q, two).score
    same = record("d", facts=(("birth_date", "1850"),))
    assert "SOURCE_SUPPORT" not in codes(compare_records(q, same))


def test_limits_ties_order_minimum_and_roundtrip():
    records = [record(f"m-{i:03}") for i in reversed(range(120))]
    engine = MatchingEngine(CollectionCandidateSource(records))
    cfg = SearchConfig(max_candidates=7, max_results=3)
    result = engine.search(record(), cfg)
    assert result.checked_candidates == 7 and result.pool_size == 120 and result.truncated
    assert [m.candidate_id for m in result.candidates] == ["m-000", "m-001", "m-002"]
    assert result == engine.search(record(), cfg)
    assert result == SearchResult.model_validate_json(result.model_dump_json())
    assert not engine.search(record(), SearchConfig(min_score=80)).candidates
    assert not engine.search(record(), SearchConfig(ambiguous_query="empty")).candidates
    with pytest.raises(ValueError, match="Ambiguous"):
        engine.search(record(), SearchConfig(ambiguous_query="error"))
    assert engine.search(records[0]).pool_size == 119


def test_ranking_favors_multiple_features_and_configurable_weights():
    q = record(facts=(("birth_date", "1850"), ("occupation", "учитель")))
    a = record("a")
    b = record("b", facts=(("birth_date", "1850"), ("occupation", "учитель")))
    result = MatchingEngine(CollectionCandidateSource([a, b])).search(q)
    assert [m.candidate_id for m in result.candidates] == ["b", "a"]
    assert all(m.config_sha256 == ScoreConfig().fingerprint for m in result.candidates)
    cfg = ScoreConfig(birth=0, social=0, source=0)
    assert compare_records(q, b, config=cfg).score == compare_records(q, a, config=cfg).score
    assert result.candidates[0].positives[0].left_values


def test_source_provenance_and_versions_and_fact_revision():
    q = record(facts=(("birth_date", "1850"),))
    m = compare_records(q, record("b", facts=(("birth_date", "1850"),)))
    e = next(e for e in m.explanations if e.code == "BIRTH_DATE_PERIOD_COMPATIBLE")
    assert e.evidence[0].fact_id == "fact-q-0" and e.evidence[0].revision == 1
    assert e.evidence[0].input_version_ids == ("text-q",)
    assert e.evidence[0].source_refs[0].document_id == "doc-q"
    assert e.description and e.left_values and e.right_values


def test_alternative_name_and_self_exclusion_and_duplicate_id_validation():
    a = record(name="Сидоров Иван", aliases=("Петров Иван",))
    b = record("b", name="Петров Иван")
    assert "NAME_VARIANT_MATCH" in codes(compare_records(a, b))
    assert MatchingEngine(CollectionCandidateSource([b])).search(a).candidates
    with pytest.raises(ValueError, match="Duplicate"):
        CollectionCandidateSource([b, b])
    assert not MatchingEngine(CollectionCandidateSource([a])).search(a).candidates


def test_attribute_only_query_and_missing_name_do_not_drop_candidates():
    q = record(name="", parts=False, facts=(("residence", "Самара"),))
    b = record("b", facts=(("residence", "Самара"),))
    assert MatchingEngine(CollectionCandidateSource([b])).search(q).candidates


def test_positive_and_conflicting_assertions_do_not_cancel_explanations():
    a = record(facts=(("birth_date", "1850"),))
    b = record("b", facts=(("birth_date", "1850"), ("birth_date", "1870")))
    match = compare_records(a, b)
    assert match.positives and match.contradictions
    assert sum(e.impact for e in match.explanations if e.code == "BIRTH_DATE_CONFLICT") == -25


def test_actual_b03_output_can_be_searched_without_another_normalizer():
    from genealogy_extraction import BaselineExtractor, ExtractionRequest
    from genealogy_matching import from_extraction

    extraction = BaselineExtractor().extract(
        ExtractionRequest(
            document_id="document",
            page_id="page",
            source_id="source",
            input_version_id="version",
            text="Петровъ Иванъ Ивановичъ родился 1850\nПетров Иван Иванович родился 1850",
        )
    )
    ds = from_extraction(extraction)
    records = [prepare_record(ds, m.id) for m in ds.mentions]
    assert len(records) == 2
    result = MatchingEngine(CollectionCandidateSource(records)).search(records[0])
    assert result.candidates[0].candidate_id == records[1].record.mention.id
    assert "BIRTH_DATE_PERIOD_COMPATIBLE" in codes(result.candidates[0])


def test_configuration_validates_nonfinite_and_budget_and_versions():
    from pydantic import ValidationError

    for kwargs in ({"min_score": float("nan")}, {"min_score": float("inf")}, {"max_candidates": 0}):
        with pytest.raises(ValidationError):
            SearchConfig(**kwargs)
    with pytest.raises(ValidationError):
        ScoreConfig(full=float("inf"))
    q = record()
    with pytest.raises(ValueError, match="same configuration"):
        MatchingEngine(CollectionCandidateSource([q]), score_config=ScoreConfig(birth=0))
    stale = q.model_copy(update={"input_status": "stale"})
    assert "STALE_INPUT" in codes(compare_records(stale, record("b")))


def test_order_and_many_unrelated_records_do_not_require_full_comparison():
    q = record()
    records = [
        record("a", facts=(("residence", "Самара"),)),
        record("z", facts=(("birth_date", "1850"),)),
    ]
    engine = MatchingEngine(CollectionCandidateSource(records))
    assert [c.candidate_id for c in engine.search(q, SearchConfig(order="id_asc")).candidates] == [
        "a",
        "z",
    ]
    assert not engine.search(record(name="Джон Смит", parts=False)).candidates


def test_long_attributes_are_preserved_without_overflowing_name_normalization():
    q = record(facts=(("occupation", "а" * 600),))
    b = record("b", facts=(("occupation", "б" * 600),))
    assert "SOCIAL_DIFFERENT" in codes(compare_records(q, b))
    assert MatchingEngine(CollectionCandidateSource([b])).search(q).candidates


def test_tentative_alternative_does_not_receive_full_name_credit():
    a = record(name="Сидоров Иван", aliases=("Петров Иван",))
    b = record("b", name="Петров Иван")
    mention = a.record.mention
    uncertain = mention.model_copy(
        update={
            "alternative_names": (
                mention.alternative_names[0].model_copy(update={"kind": "tentative"}),
            )
        }
    )
    tentative = a.model_copy(update={"record": a.record.model_copy(update={"mention": uncertain})})
    regular = compare_records(a, b)
    weak = compare_records(tentative, b)
    assert regular.score - weak.score == 6
    assert weak.status == "proposed"
