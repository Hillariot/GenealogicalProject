"""Independent event controls and adversarial replies for the batch reviewer."""

import json
from pathlib import Path

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_life import place_value
from genealogy_extraction.semantic_v4 import analyze
from genealogy_extraction.semantic_v41 import catalog, checked_extra
from test_semantic_resume import Memory
from test_semantic_scheduler import config
from test_semantic_v41 import run

A = "Николай Григорьевич Горин"
B = "Максим Львович Жуков"
BORN = "2 января 1890 года"
DIED = "9 мая 1950 года"


def all_votes(tmp_path, text):
    tmp_path.mkdir(exist_ok=True)
    rec = analyze(text, 5)[0]
    keys = [f"F{i + 1}" for i, _ in enumerate(catalog(rec, 0, len(text)))]
    result = run(tmp_path, text, [dict(confirmed=keys)])
    assert all(r.status == "completed" for r in result.reviews)
    restored = rebuild(result.request, [r.semantic_window for r in result.reviews])[1]
    assert set(restored) == {f.id for f in result.facts}
    for f in result.facts:
        span = next(s for s in result.spans if s.entity_id == f.id)
        assert f.source_refs[0].quote == text[span.start : span.end]
    return result


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ярославле", "Ярославль"),
        ("Москве", "Москва"),
        ("Перми", "Пермь"),
        ("Казани", "Казань"),
        ("Нижнем Новгороде", "Нижний Новгород"),
        ("Ростове-на-Дону", "Ростов-на-Дону"),
        ("Санкт-Петербурге", "Санкт-Петербург"),
        ("Самаре", "Самаре"),  # Самар or Самара
        ("Пушкине", "Пушкине"),  # Пушкин or Пушкино
        ("Сочи", "Сочи"),
        ("Зареченскослове", "Зареченскослове"),
    ],
)
def test_locality_display_preserves_exact_source(tmp_path, raw, expected):
    pytest.importorskip("pymorphy3")
    text = f"{A} родился в {raw} {BORN}."
    result = all_votes(tmp_path, text)
    assert len(result.mentions) == 1
    assert {f.predicate: f.value.value for f in result.facts} == {
        "birth_place": expected,
        "birth_date": "1890-01-02",
    }
    place = next(f for f in result.facts if f.predicate == "birth_place")
    assert raw in place.source_refs[0].quote and raw in place.value.original


def test_no_morphology_no_guess(monkeypatch):
    from genealogy_extraction import semantic_life

    def missing():
        raise ImportError

    monkeypatch.setattr(semantic_life, "_russian_morphology", missing)
    semantic_life._geographic_lemma.cache_clear()
    try:
        assert place_value("в Казани", "Казани") == "Казани"
    finally:
        semantic_life._geographic_lemma.cache_clear()


@pytest.mark.parametrize(
    "text",
    [
        f"{A} родился в Казани {BORN} и скончался в Перми {DIED}.",
        f"{A} родился {BORN} в Казани. Он умер {DIED} в Перми.",
        f"{A} родился {BORN} в г. Казани, умер {DIED} в г. Перми.",
    ],
)
def test_different_events_keep_their_own_places_and_dates(tmp_path, text):
    pytest.importorskip("pymorphy3")
    r = all_votes(tmp_path, text)
    assert len(r.facts) == 4
    assert {f.predicate: f.value.value for f in r.facts} == {
        "birth_date": "1890-01-02",
        "birth_place": "Казань",
        "death_date": "1950-05-09",
        "death_place": "Пермь",
    }


@pytest.mark.parametrize(
    "tail",
    [
        ", затем жил в Киеве.",
        ", был крещён в Киеве.",
        f", его мать умерла {DIED} в Киеве.",
        f". Она умерла {DIED} в Киеве.",
        f". Его жена умерла {DIED} в Киеве.",
        f", а выписка выдана {DIED}.",
    ],
)
def test_secondary_events_do_not_replace_birth(tmp_path, tail):
    r = all_votes(tmp_path, f"{A} родился {BORN}" + tail)
    assert [(f.predicate, f.value.value) for f in r.facts] == [("birth_date", "1890-01-02")]


@pytest.mark.parametrize(
    "qualifier", ["до", "после", "ок.", "около", "примерно", "приблизительно", "ориентировочно"]
)
def test_date_qualifier_survives_temporal_normalization(tmp_path, qualifier):
    text = f"{A} родился {qualifier} {BORN}."
    r = all_votes(tmp_path, text)
    assert not r.facts


def test_named_child_and_unnamed_child(tmp_path):
    r = all_votes(
        tmp_path / "unnamed", f"У Николая Григорьевича Горина родился сын {BORN} в Казани."
    )
    assert not r.facts
    r = all_votes(tmp_path / "named", f"У них родился сын {A} {BORN}.")
    assert [f.value.value for f in r.facts] == ["1890-01-02"]


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        (f"{A} родился {BORN}. {B} родился {DIED}.", "birth_date", "1950-05-09"),
        (f"{A} родился {BORN}, а {B} родился {DIED}.", "birth_date", "1950-05-09"),
        (f"{A} родился {BORN}, {B} умер {DIED}.", "death_date", "1950-05-09"),
        (f"{A} был свидетелем, а {B} родился {DIED}.", "birth_date", "1950-05-09"),
        (f"{A} родился {BORN}. Его мать умерла {DIED}.", "death_date", "1950-05-09"),
        (f"{A} родился {BORN} и участвовал в войне {DIED}.", "birth_date", "1950-05-09"),
        (f"{A} родился {BORN}, умер {DIED}.", "birth_date", "1950-05-09"),
        (f"{A} родился {BORN}, умер {DIED}.", "death_date", "1890-01-02"),
        (f"{A} родился {BORN} и работал в Киеве.", "birth_place", "Киеве"),
        (f"{A} родился в Твери. {B} родился в Киеве.", "birth_place", "Киеве"),
        (f"{A} родился {BORN} в Москве.", "birth_place", "Горин"),
        (f"{A} родился {BORN} в Казани и умер {DIED} в Перми.", "death_place", "Казани"),
        (f"{A} родился {BORN}. Он был похоронен {DIED}.", "birth_date", "1950-05-09"),
    ],
)
def test_reject_cross_event_claims_even_with_a_verbatim_quote(text, kind, value):
    r = analyze(text, 5)[0]
    assert checked_extra(text, r, 0, len(text), (kind, "P01", None, value, 0, len(text))) is None


def test_nominative_is_bound_to_source_form():
    pytest.importorskip("pymorphy3")
    text = f"{A} родился в Казани."
    r = analyze(text, 5)[0]
    row = checked_extra(text, r, 0, len(text), ("birth_place", "P01", None, "Казань", 0, len(text)))
    assert row[3] == "Казани"


@pytest.mark.parametrize("kind", ["parent", "spouse"])
def test_co_workers_have_no_family_claim(tmp_path, kind):
    text = f"{A} и {B} работали вместе."
    r = run(tmp_path, text, [dict(additional_facts=[[kind, "P01", "P02", None, text]])])
    assert not r.facts and r.diagnostics.semantic_stages["semantic_41"]["unsupported"] == 1


@pytest.mark.parametrize("index", [8, 9])
def test_old_neural_layout_does_not_change_results(tmp_path, index):
    class OldBatch(Memory):
        def open(self, key, compatible_keys=()):
            return super().open(compatible_keys[index])

    text = f"{A} родился {BORN} в Перми."
    ledger = OldBatch(config(tmp_path / "db", 1))
    old = run(tmp_path, text, [dict(confirmed=["F1", "F2"])], store=ledger)
    assert old.reviews[0].semantic_window.v4_revision == 4
    assert "Перми" in {f.value.value for f in old.facts}
    assert run(tmp_path, text, [], store=ledger).facts == old.facts


def test_synthetic_event_corpus(tmp_path, monkeypatch):
    pytest.importorskip("pymorphy3")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from genealogy_extraction.qwen import QwenSettings
    from verify_semantic_v41 import run_case, simulator, validate

    path = Path(__file__).parent / "fixtures/v41_events.json"
    for i, case in enumerate(json.loads(path.read_text(encoding="utf-8"))):
        validate(case)
        stats = run_case(
            case,
            QwenSettings(semantic_version="4.1", semantic_pool=config(tmp_path / f"db-{i}", 2)),
            simulator(),
        )
        assert stats["all"]["fp"] == stats["all"]["fn"] == 0, (i, stats["scores"])
        assert stats["complete"] and stats["replay_ok"]
        assert not stats["quotes_invalid"] and not stats["homonym_merges"]


def test_two_people_two_places_within_one_sentence(tmp_path):
    pytest.importorskip("pymorphy3")
    result = all_votes(tmp_path, f"{A} родился {BORN} в Омске, а {B} родился {DIED} в Воронеже.")
    labels = {m.id: m.name.value for m in result.mentions}
    assert {(labels[f.subject_id], f.predicate, f.value.value) for f in result.facts} == {
        (A, "birth_date", "1890-01-02"),
        (A, "birth_place", "Омск"),
        (B, "birth_date", "1950-05-09"),
        (B, "birth_place", "Воронеж"),
    }
