"""Invented OCR-style source occurrences, strict checkpoint validation."""

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_v4 import analyze, wire_name
from test_semantic_coverage import published
from test_semantic_v4 import execute
from test_semantic_v43 import run

INITIALS = "А.\nБ. Иванов"
SIBLING = "Виктор Данилович Серов"
SOURCE = INITIALS + f" родился 1 января 1900 года. {SIBLING} родился 5 мая 1901 года."


@pytest.mark.parametrize("version", ["4.0", "4.1", "4.2", "4.3"])
def test_source_initials_with_line_break_keep_exact_span_and_sibling_facts(tmp_path, version):
    result = (
        execute(tmp_path, SOURCE)[0]
        if version == "4.0"
        else run(tmp_path, SOURCE, version=version)[0]
    )
    assert set(published(result)) == {("birth_date", "1900-01-01"), ("birth_date", "1901-05-05")}
    initial = next(m for m in result.mentions if m.original_text == INITIALS)
    assert initial.name.value == "А. Б. Иванов"
    assert initial.source_refs[0].quote == INITIALS
    span = next(s for s in result.spans if s.entity_id == initial.id)
    assert SOURCE[span.start : span.end] == INITIALS
    states = [r.semantic_window for r in result.reviews]
    rebuilt = rebuild(result.request, states)
    assert set(rebuilt[0]) == {m.id for m in result.mentions}
    assert set(rebuilt[1]) == {f.id for f in result.facts}
    for state in states:
        for _, name, *_ in state.candidates["people"]:
            assert name.isprintable()
    bad = [s.model_copy(deep=True) for s in states]
    row = next(p for s in bad for p in s.candidates["people"] if p[1] == "А. Б. Иванов")
    row[1] = "А. Б. Петров"
    with pytest.raises(ValueError, match="Participant addresses differ"):
        rebuild(result.request, bad)


@pytest.mark.parametrize("revision", [3, 5, 6, 7, 8])
def test_tab_combined_and_overlong_ocr_names_are_not_fabricated(revision):
    too_long = "А" + "а" * 210 + " Петров"
    source = f"Александр\tПетрович Иванов. {too_long}. {SIBLING} родился 5 мая 1901 года."
    mentions = [m for rec in analyze(source, revision) for m in rec.mentions]
    assert any(m.name == SIBLING for m in mentions)
    assert all("\t" not in m.name and len(m.name) <= 200 for m in mentions)
    assert all(source[m.start : m.end] == m.name for m in mentions)


def test_overlong_ocr_name_is_abstained_without_discarding_sibling(tmp_path):
    malformed = "А" + "а" * 210 + " Петров"
    source = f"{malformed} родился 1 января 1900 года. {SIBLING} родился 5 мая 1901 года."
    result, _ = run(tmp_path, source, version="4.3")
    assert set(published(result)) == {("birth_date", "1901-05-05")}
    assert all(m.original_text == SIBLING for m in result.mentions)
    assert result.diagnostics.semantic_stages["semantic_43"]["invalid_source_mentions"] == 1
    assert any(r.semantic_window.v4_review for r in result.reviews)


@pytest.mark.parametrize("separator", ["\t", "\v", "\f", "\x1c", "\u2028", "\n\n", "\r\n \r\n"])
def test_name_normalization_does_not_join_columns_or_record_boundaries(separator):
    assert wire_name(f"А.{separator}Б. Иванов") is None


def test_single_crlf_wrap_is_preserved_as_printable_name():
    assert wire_name("А.\r\nБ. Иванов") == "А. Б. Иванов"
