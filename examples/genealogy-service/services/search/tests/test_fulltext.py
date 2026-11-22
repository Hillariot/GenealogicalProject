import hashlib

import pytest
from genealogy_matching.models import TextVersion
from genealogy_search import IndexEvidenceError, SearchQuery, StoredText
from genealogy_search.fulltext import (
    decode_cursor,
    encode_cursor,
    make_hit,
    prepare_text,
    verified_matches,
)
from genealogy_search.postgres import candidate_sql
from pydantic import ValidationError


def test_original_spans_and_historical_forms():
    text = "😀 Въ селѣ Іоаннъ Ѳедоровъ купилъ хлебъ."
    prepared = prepare_text(SearchQuery(text="селе Иоанн Федоров хлеб"))
    spans = verified_matches(text, prepared)
    assert [text[a:b] for a, b in spans] == ["селѣ", "Іоаннъ", "Ѳедоровъ", "хлебъ"]
    # NFKC and casefold can change lengths; source intervals remain original.
    assert verified_matches("ﬀ Straße", prepare_text(SearchQuery(text="ff strasse"))) == (
        (0, 1),
        (2, 8),
    )


def test_exact_and_normalized_phrase_semantics():
    text = "Въ селѣ Іоаннъ. В селах жили люди."
    assert verified_matches(text, prepare_text(SearchQuery(text="селѣ Іоаннъ", mode="exact"))) == (
        (3, 14),
    )
    assert verified_matches(text, prepare_text(SearchQuery(text='"селе Иоанн"'))) == ((3, 14),)
    assert (
        verified_matches(text, prepare_text(SearchQuery(text="селе Иоанн", mode="exact"))) is None
    )
    assert verified_matches(text, prepare_text(SearchQuery(text='"Иоанн селе"'))) is None
    assert verified_matches(text, prepare_text(SearchQuery(text="селом"))) is None


def test_prefix_is_explicit_and_not_arbitrary_substring_or_fuzzy():
    text = "Объявленіе о продаже"
    assert verified_matches(text, prepare_text(SearchQuery(text="объяв"), prefix=True)) == (
        (0, 10),
    )
    assert verified_matches(text, prepare_text(SearchQuery(text="явлен"), prefix=True)) is None
    with pytest.raises(NotImplementedError):
        prepare_text(SearchQuery(text="обявление", mode="fuzzy"))
    with pytest.raises(ValueError):
        prepare_text(SearchQuery(text="об"), prefix=True)
    with pytest.raises(ValueError):
        prepare_text(SearchQuery(text="объявление", mode="exact"), prefix=True)


@pytest.mark.parametrize("text", [None, "", "  ", b"\xff", "x" * 10001])
def test_invalid_contract_inputs(text):
    with pytest.raises(ValidationError):
        SearchQuery(text=text)


@pytest.mark.parametrize("text", ["\ud800", "a\x00b", "слово " * 65, "а" * 129])
def test_retrieval_input_bounds(text):
    with pytest.raises(ValueError):
        prepare_text(SearchQuery(text=text))


def test_special_and_sql_like_values_are_data():
    assert not prepare_text(SearchQuery(text="'!@#$%^&*()--;")).terms
    prepared = prepare_text(SearchQuery(text="'; DROP TABLE documents; SELECT 1 --"))
    sql, params = candidate_sql(prepared)
    assert "DROP" not in sql and "documents;" not in sql
    assert params["term_0"] == "drop"
    assert "@@" in sql and "LIKE" not in sql and params["take"] == 101


def test_unsupported_fields_offset_and_missing_text_fail():
    for query in [SearchQuery(surname="Петров"), SearchQuery(text="село", place="Казань")]:
        with pytest.raises(NotImplementedError):
            prepare_text(query)
    with pytest.raises(ValueError):
        prepare_text(SearchQuery(text="село", offset=1000000))


def test_cursor_query_binding_and_validation():
    prepared = prepare_text(SearchQuery(text="село"))
    key = ("source", "document", "page")
    cursor = encode_cursor(prepared, key, "a" * 64)
    assert decode_cursor(cursor, prepared) == (key, "a" * 64)
    for bad in ["!", "e30=", cursor + "!", "a" * 2049]:
        with pytest.raises(ValueError):
            decode_cursor(bad, prepared)
    with pytest.raises(ValueError):
        decode_cursor(cursor, prepare_text(SearchQuery(text="земля")))


def test_citation_version_digest_offsets_and_bounded_snippet():
    text = "начало " + "Въ селѣ Іоаннъ " * 100
    sha = hashlib.sha256(text.encode()).hexdigest()
    saved = StoredText(
        version=TextVersion(
            id="v1", document_id="d1", page_id="p1", source_id="s1", text=text, sha256=sha
        ),
        artifact_sha256="a" * 64,
    )
    row = dict(
        text_id="v1",
        document_id="d1",
        page_id="p1",
        source_id="s1",
        source_metadata={"text_sha256": sha},
        current=True,
        state="current",
    )
    hit = make_hit(row, saved, prepare_text(SearchQuery(text="селе Иоанн")))
    assert hit.schema_version == "c-03.3"
    assert len(hit.quote) <= 360 and hit.quote == text[hit.start : hit.end]
    assert hit.mention_id is None and hit.text_artifact_sha256 == "a" * 64
    assert [h.quote for h in hit.highlights] == ["селѣ", "Іоаннъ"]
    assert hit.text_url == "/api/v1/documents/d1/results/v1"
    assert hit.image_url == "/api/v1/documents/d1/pages/p1/image"
    for changed in [
        {"text_id": "v2"},
        {"page_id": "p2"},
        {"source_id": "s2"},
        {"source_metadata": {"text_sha256": "b" * 64}},
    ]:
        with pytest.raises(IndexEvidenceError):
            make_hit(row | changed, saved, prepare_text(SearchQuery(text="селе")))


def test_exact_phrase_respects_word_boundaries():
    assert (
        verified_matches("объявленіе", prepare_text(SearchQuery(text="леніе", mode="exact")))
        is None
    )


def test_long_page_verification_near_page_bound_and_repeated_query_terms():
    text = "начало " + "описание " * 200000 + "конец"
    spans = verified_matches(text, prepare_text(SearchQuery(text="начало конец конец")))
    assert spans == ((0, 6), (len(text) - 5, len(text)))
    assert verified_matches(text, prepare_text(SearchQuery(text="отсутствует"))) is None
