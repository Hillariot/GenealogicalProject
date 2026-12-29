"""Run from the normal extractor and graph verifier, with the production admission path."""

from collections import Counter

import pytest
from genealogy_extraction.semantic_benchmark import score_graph
from genealogy_extraction.semantic_resume import ContinueSemantic
from genealogy_extraction.semantic_v4 import analyze, validate_rows
from test_semantic import completion, sample
from test_semantic_resume import Memory
from test_semantic_scheduler import config, runtime


def execute(tmp_path, text, rows=(), db=None):
    cfg = config(tmp_path / "db", 2)
    calls = []

    def respond(host, body):
        calls.append(body["messages"][0]["content"])
        return completion(dict(rows=list(rows)))

    engine = runtime(cfg, respond, review=0)
    engine.client.settings = engine.client.settings.model_copy(update={"semantic_version": "4.0"})
    engine.semantic_store = db or Memory(cfg)
    return engine.extract(sample(text)), calls, engine.semantic_store


def test_collective_dates_and_projection(tmp_path):
    text = "Иван Петрович Громов и Анна Ильинична Громова поженились. У этой пары родились сын Лев Иванович Громов — 5 мая 1997 года, и дочь Нина Ивановна Громова — 4 мая 2001 года."
    result, calls, db = execute(tmp_path, text)
    assert Counter(f.predicate for f in result.facts) == {"spouse": 1, "parent": 4, "birth_date": 2}
    gold = dict(
        people=[
            [name, d, None]
            for name, d in [
                ("Иван Петрович Громов", None),
                ("Анна Ильинична Громова", None),
                ("Лев Иванович Громов", "1997-05-05"),
                ("Нина Ивановна Громова", "2001-05-04"),
            ]
        ],
        parents=[[3, 1], [3, 2], [4, 1], [4, 2]],
        marriages=[[1, 2, None]],
        surname_changes=[],
        text=text,
    )
    assert score_graph(result, gold)["graph"]["parents"]["tp"] == 4
    resumed, more, _ = execute(tmp_path, text, db=db)
    assert not more and resumed.facts == result.facts


def test_unknown_does_not_invent_and_correction_is_local(tmp_path):
    text = "Иван Кузьмич Орлов и Дарья Никитична Орлова поженились.\r\n\r\nАнна Петровна Седова родилась (1980 или 1981)."
    result, calls, _ = execute(
        tmp_path,
        text,
        [["birth_date", "P03", "1981-01-01", "L131"], ["birth_date", 1, "1980-01-01"]],
    )
    assert len(calls) == 2 and "Орлов" not in calls[0] and "P03" in calls[0]
    assert [f.predicate for f in result.facts] == ["spouse"]
    assert result.diagnostics.semantic_stages["v4"]["review"] >= 1


def test_large_index_and_rows():
    text = "\r\n".join(["Иван Ильич Орлов родился."] * 130)
    record = analyze(text)[0]
    counts = Counter()
    rows = list(
        validate_rows(
            [[1, 2], ["P130", "P130"], ["P100", "P105", "L131"]], record, "parent", counts
        )
    )
    assert rows == [("P100", "P105")]
    assert text[record.mentions[-1].start : record.mentions[-1].end] == "Иван Ильич Орлов"


def test_frozen_engine(tmp_path):
    from genealogy_extraction.v336.semantic import SemanticExtractor
    from test_semantic_scheduler import BIRTH, GOOD

    engine = runtime(
        config(tmp_path / "old", 1), lambda *_: completion(GOOD), review=0, tokenize=lambda _: 100
    )
    old = SemanticExtractor(engine.client)
    result = old.extract(sample(BIRTH))
    assert [f.predicate for f in result.facts] == ["birth_date"]


def test_verified_specialty_and_tamper(tmp_path):
    text = "Иван Петрович Громов приходится отцом Льву Ивановичу Громову."
    result, calls, _ = execute(tmp_path, text, [["P01", "P02", "L131"], ["P02", "P01"], [3, 1]])
    assert len(calls) == 2
    assert [f.predicate for f in result.facts] == ["parent"]
    assert result.diagnostics.semantic_stages["v4"]["unsupported"] >= 1
    assert set(result.reviews[0].semantic_window.v4_selection) == {(0, 0)}


def test_direct_negative_and_nonbiological(tmp_path):
    text = (
        "Иван Львович Дроздов — отец Анны Ивановны Дроздовой. "
        "Иван Львович Дроздов не был отцом Анны Ивановны Дроздовой. "
        "Иван Львович Дроздов — отчим Нины Павловны Буловой."
    )
    out, calls, _ = execute(tmp_path, text)
    assert not out.facts
    assert len(calls) <= 2
    assert out.diagnostics.semantic_stages["v4"]["review"] > 0


def test_second_family_and_list(tmp_path):
    text = (
        "Лев Антонович Грачев и Ольга Олеговна Грачева поженились. Их сын Антон Львович Грачев. "
        "Они развелись. Второй брак Льва Антоновича Грачева и Марии Никитичны Орловой заключён 2 марта 1989 года. "
        "Их общая дочь Ирина Львовна Грачева."
    )
    out, _, _ = execute(tmp_path, text)
    assert sum(f.predicate == "spouse" for f in out.facts) == 2
    assert sum(f.predicate == "parent" for f in out.facts) == 4
    assert not any(f.predicate == "birth_date" for f in out.facts)
    assert any(f.predicate == "divorce" for f in out.facts)


def test_archive_and_no_inherited_child(tmp_path):
    text = (
        "15 марта 1989 года Семен Петрович Громов и Анна Никитична Громова поженились. "
        "Справка от 19 августа 1989 года. Их дочь Ирина Семеновна Громова."
    )
    result, _, _ = execute(tmp_path, text)
    assert {f.predicate for f in result.facts} == {"marriage_date", "spouse"}


def test_death_date_with_place(tmp_path):
    result, _, _ = execute(tmp_path, "Иван Львович Орлов умер 12 апреля 1901 года в Туле.")
    assert {f.predicate for f in result.facts} == {"death_date", "death_place"}


def test_pause_restores_completed_units(tmp_path):
    text = "Иван Петрович Орлов родился 1 мая 1900 года.\r\n\r\nПетр Иванович Орлов не был отцом Сергея Андреевича Орлова."
    result, calls, store = execute(tmp_path, text)
    restored, again, _ = execute(tmp_path, text, db=store)
    assert restored.facts == result.facts and not again and len(calls) == 1
    assert len(restored.reviews) == 2 and len(result.facts) == 1


def test_incomplete_ledger_cannot_rebind_malformed_row(tmp_path):
    result, _, _ = execute(tmp_path, "Андрей Петрович Орлов родился 31 февраля 1902 года.")
    assert not result.facts
    assert result.diagnostics.semantic_stages["v4"]["review"]


def test_server_projection(tmp_path, monkeypatch):
    from pathlib import Path
    from time import monotonic

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v4 import PrivateLedger, QwenSettings, one, transport

    cfg = config(tmp_path / "db", 2)
    settings = QwenSettings(semantic_pool=cfg, semantic_version="4.0", review_max_calls=0)
    request = sample("Лев Иванович Орлов — отец Антона Львовича Орлова.")
    store = PrivateLedger(cfg, monotonic() + 20)
    result = one(request, settings, store, transport("simulate", {}), None)
    assert result["graph_nodes"] == 2
    assert result["plan_complete"]


def test_measured_facts_are_source_bound(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v4 import evaluate

    text = "Иван Петрович Грачев родился 19 мая 1927 года."
    result, _, _ = execute(tmp_path, text)
    gold = dict(
        mentions={"F01": [[0, text.index(" родился")]]},
        facts=[["birth_date", "F01", None, "1927-05-19"]],
        categories=["birth_date"],
    )
    metrics = evaluate(result, gold)
    assert metrics["by_type"]["birth_date"]["tp"] == 1
    assert not metrics["bad_quotes"]


def test_repeated_same_and_different_people(tmp_path):
    text = (
        "Иван Петрович Грачев родился 19 мая 1927 года в Ржеве. "
        "Тот же Иван Петрович Грачев умер 20 мая 1997 года. "
        "Другой Иван Петрович Грачев родился 19 мая 1927 года в Самаре."
    )
    result, _, _ = execute(tmp_path, text)
    assert len(result.mentions) == 2
    assert sum(f.predicate == "birth_date" for f in result.facts) == 2
    assert sum(f.predicate == "death_date" for f in result.facts) == 1


def test_spouses_only_are_not_parents(tmp_path):
    text = "Тимофей Павлович Сомов и Мария Антоновна Сомова поженились. Улица Солнечная. Юрий Тимофеевич Сомов родился 2 мая 1923 года."
    result, _, _ = execute(tmp_path, text)
    assert not any(f.predicate == "parent" for f in result.facts)


def test_partial_date_and_list_explanation(tmp_path):
    text = (
        "Илья Никитич Ларин и Ольга Олеговна Ларина поженились. Их дети:\r\n"
        "— Андрей Ильич Ларин — 12 июня 1974 года\r\n"
        "— Юлия Ильинична Ларина — 10 мая 1977 года.\r\nУказаны даты рождения."
    )
    result, _, _ = execute(tmp_path, text)
    assert sum(f.predicate == "parent" for f in result.facts) == 4
    assert {f.value.value for f in result.facts if f.predicate == "birth_date"} == {
        "1974-06-12",
        "1977-05-10",
    }


def test_model_rejected_if_altered_polarity(tmp_path):
    text = "Яков Петрович Громов не приходится отцом Льву Яковлевичу Громову."
    result, _, _ = execute(tmp_path, text, [["P01", "P02", "L1"]])
    assert not result.facts


def test_fuzzy_birth_and_marriage_in_one_clause(tmp_path):
    result, _, _ = execute(
        tmp_path,
        "Иван Петрович Левин родился неизвестно когда, дата заключения брака 19 августа 1989 года.",
    )
    assert not any(f.predicate == "birth_date" for f in result.facts)


def test_tampering_with_stored_grammar_ref_fails_closed(tmp_path):
    from genealogy_extraction.semantic import rebuild

    result, _, _ = execute(tmp_path, "Игорь Назарович Карпов родился 19 июня 1960 года.")
    state = result.reviews[0].semantic_window.model_copy(deep=True)
    state.candidates["people"][0][1] = "Петр Иванович Орехов"
    import pytest

    with pytest.raises(ValueError):
        rebuild(result.request, [state])


def test_manifest_offline(tmp_path, monkeypatch, capsys):
    import json
    from pathlib import Path
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import verify_semantic_v4 as probe

    digest = "b" * 40
    req = sample("Лев Иванович Крылов родился 11 ноября 1900 года.")
    (tmp_path / "input.json").write_text(req.model_dump_json(), encoding="utf-8")
    (tmp_path / "manifest.json").write_text(
        json.dumps({"cases": [{"input": "input.json", "sha256": probe.sha(req.text)}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        probe.subprocess,
        "run",
        lambda cmd, **_: SimpleNamespace(stdout=digest.encode() if "rev-parse" in cmd else b""),
    )
    monkeypatch.setattr(
        probe.sys, "argv", ["probe", "--sha", digest, "--manifest", str(tmp_path / "manifest.json")]
    )
    assert probe.main() == 3
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(rows) == 3 and rows[1]["calls"] == 0 and rows[0]["verified"] == len(req.text)
    assert "Крылов" not in json.dumps(rows, ensure_ascii=False)


def test_year_precision_is_preserved(tmp_path):
    result, _, _ = execute(tmp_path, "Лев Иванович Шаров родился в 1877 году.")
    assert [(row.predicate, row.value.value) for row in result.facts] == [("birth_date", "1877")]


def test_negated_birth_and_invalid_historical_date(tmp_path):
    text = "Андрей Петрович Грачев не родился 19 августа 1989 года. В архивной описи 19 августа 1989 года."
    result, _, _ = execute(tmp_path, text)
    assert not result.facts


def test_paired_graph_negative_constraints(tmp_path):
    text = "Семен Петрович Марков и Любовь Антоновна Маркова поженились. Их общая дочь Ольга Семеновна Маркова. Вера Львовна Маркова не является биологической матерью Ольги Семеновны Марковой."
    result, _, _ = execute(tmp_path, text)
    assert sum(f.predicate == "parent" for f in result.facts) == 2
    assert sum(f.predicate == "spouse" for f in result.facts) == 1


def test_collective_another_record(tmp_path):
    text = (
        "Михаил Игоревич Сомов и Тамара Олеговна Сомова поженились. Их родные дети: Лев Михайлович Сомов, Анна Михайловна Сомова.\n\n"
        "Олег Тимофеевич Градов и Вера Ильинична Градова поженились. Их дочь Мария Олеговна Градова."
    )
    result, _, _ = execute(tmp_path, text)
    assert len(result.reviews) == 2
    assert sum(f.predicate == "parent" for f in result.facts) == 6


def test_public_gold_and_publication(monkeypatch, tmp_path):
    import json
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from verify_semantic_v4 import evaluate

    fixture = Path(__file__).parent / "fixtures" / "v4"
    source = json.loads((fixture / "sample.json").read_text(encoding="utf-8"))
    labels = json.loads((fixture / "gold.json").read_text(encoding="utf-8"))
    result, _, _ = execute(tmp_path, source["text"])
    metrics = evaluate(result, labels)
    assert metrics["graph"]["parents"]["tp"] == 2
    assert not metrics["discrepancies"]
    assert metrics["evidence"] == {"tp": 3, "fp": 0, "fn": 0}
    assert not metrics["homonym_merges"]


def test_colliding_birthdates_and_unresolved_age(tmp_path):
    text = (
        "Павел Семенович Белов родился 15 апреля 1920 года.\n\n"
        "Другой Павел Семенович Белов родился 15 апреля 1920 года.\n\n"
        "Павел Семенович Белов родился 21 декабря 1920 года.\n\n"
        "Павел Семенович Белов родился 21 декабря 1920 года.\n\n"
        "Павел Семенович Белов — отец Ивана Павловича Белова.\n\n"
        "Павел Семенович Белов родился 15 апреля 1920 года."
    )
    result, _, _ = execute(tmp_path, text)
    assert len(result.mentions) == 7
    assert len({f.subject_id for f in result.facts if f.predicate == "birth_date"}) == 5


def test_new_record_stops_children(tmp_path):
    text = (
        "Илья Олегович Рудин и Ирина Львовна Рудина поженились. Их дети: Антон Ильич Рудин. "
        "Другая семья. Их дочь Марина Федоровна Рюмина."
    )
    result, _, _ = execute(tmp_path, text)
    assert sum(f.predicate == "parent" for f in result.facts) == 2


def test_five_parental_links_and_duplicate_references(tmp_path):
    text = "Иван Петрович Громов и Анна Ильинична Громова поженились. Их сын Антон Иванович Громов. Их общая дочь Полина Ивановна Громова."
    result, _, _ = execute(tmp_path, text)
    assert len(result.facts) == 5
    assert all(f.source_refs for f in result.facts)


def test_too_many_markers_or_wrong_record_does_not_spill(tmp_path):
    prefix = "Иван Ильич Романов скончался 1 июля 1911 года.\n\n"
    text = prefix + "Тимофей Александрович Орлов не был отцом Ивана Львовича Орлова."
    rows = [["no_parent", "P01", "P02", "L1"], ["unknown", "P02", "P03", "L100"]]
    result, calls, _ = execute(tmp_path, text, rows)
    assert len(calls) <= 2 and all("Романов" not in msg for msg in calls)
    assert [f.predicate for f in result.facts] == ["death_date"]


def test_inline_parent_role_and_multiple_dates(tmp_path):
    text = "У Данилы Ивановича Уварова и Инны Павловны Уваровой родились сын Иван Данилович Уваров — 17 марта 1998 года, и дочь Алла Даниловна Уварова — 10 мая 2000 года."
    result, _, _ = execute(tmp_path, text)
    assert Counter(f.predicate for f in result.facts) == {"parent": 4, "birth_date": 2}


def test_child_with_two_explicit_parents(tmp_path):
    result, _, _ = execute(
        tmp_path, "Леонид Иванович Орлов — сын Ивана Олеговича Орлова и Веры Петровны Орловой."
    )
    assert [f.predicate for f in result.facts] == ["parent", "parent"]


def test_namesake_and_steadfast_denial(tmp_path):
    text = (
        "Егор Петрович Громов и Анна Никитична Громова не были супругами. "
        "У этой пары родились сын Илья Егорович Громов — 1 мая 1933 года, дочь Вера Егоровна Громова — 22 июня 1935 года."
    )
    result, _, _ = execute(tmp_path, text)
    assert not any(f.predicate in {"parent", "spouse"} for f in result.facts)


def test_partial_local_checkpoint_rejects_bad_specialty(tmp_path):
    import pytest
    from genealogy_extraction.semantic import rebuild

    result, _, _ = execute(tmp_path, "Лев Иванович Орлов родился 15 апреля 1933 года.")
    state = result.reviews[0].semantic_window.model_copy(deep=True)
    state.v4_selection = [(3000, 151)]
    with pytest.raises(ValueError):
        rebuild(result.request, [state])


def test_verified_response_replay_after_failure(tmp_path):
    text = "Андрей Петрович Громов приходится отцом Льву Андреевичу Громову."
    first, calls, db = execute(tmp_path, text, [["P01", "P02", "L123"]])
    replay, extra, _ = execute(tmp_path, text, db=db)
    assert len(calls) == 1 and not extra
    assert replay.facts == first.facts and len(replay.facts) == 1


def test_wrong_ref_does_not_reverse_parent(tmp_path):
    result, calls, _ = execute(
        tmp_path,
        "Леонид Борисович Юдин является отцом Андрея Леонидовича Юдина.",
        [["P02", "P01", "L1"]],
    )
    assert not result.facts
    assert len(calls) == 1
    assert result.diagnostics.semantic_stages["v4"]["unsupported"] == 1


@pytest.mark.parametrize("budget", [{"max_calls": 1}, {"max_tokens": 3000}])
@pytest.mark.parametrize(
    "suffix", ["", "\n\nАнна Ивановна Седова родилась."], ids=["last", "middle"]
)
def test_budget_pause_resumes_in_same_attempt(tmp_path, suffix, budget):
    # With the fake tokenizer each generation reserves 70 + 2048 tokens.
    cfg = config(tmp_path / "db", 1, **budget)
    text = (
        "Иван Петрович Кошкин родился 13 мая 1904 года. "
        "Он не был женат на Вере Ивановне Кошкиной. "
        "Вдова Анна Петровна Милая, архивная дата смерти неизвестна."
    )
    calls = []

    def respond(_, body):
        calls.append(body["messages"][0]["content"])
        return completion(dict(rows=[]))

    def deliver():
        provider = runtime(cfg, respond, review=0)
        provider.client.settings = provider.client.settings.model_copy(
            update={"semantic_version": "4.0"}
        )
        provider.semantic_store = Memory(cfg)
        return provider.extract(sample(text + suffix))

    with pytest.raises(ContinueSemantic):
        deliver()
    assert len(calls) == 1
    if suffix:
        with pytest.raises(ContinueSemantic):
            deliver()
        assert len(calls) == 2
    result = deliver()
    assert len(set(calls)) == len(calls) == 2 + bool(suffix)
    assert [f.predicate for f in result.facts] == ["birth_date"]
    assert all(r.status == "completed" for r in result.reviews)
    assert result.diagnostics.semantic_stages["checkpoint"]["retry_pending"] == 0
    # The call cap is checked before scheduling. Token cost is only known
    # after preflight, so the following window can itself pause before sending.
    resumed = 2 if suffix and "max_tokens" in budget else 1
    assert result.diagnostics.termination_counts["retry_resumed_window_limit"] == resumed
    assert "retry_repaired_references" not in result.diagnostics.termination_counts
    assert deliver().facts == result.facts
    assert len(calls) == 2 + bool(suffix)


def test_context_overflow_is_not_a_renewable_cycle_budget(tmp_path):
    cfg = config(tmp_path / "db", 1)
    provider = runtime(
        cfg, lambda *_: pytest.fail("unexpected generation"), tokenize=lambda _: 5000
    )
    provider.client.settings = provider.client.settings.model_copy(
        update={"semantic_version": "4.0"}
    )
    provider.semantic_store = Memory(cfg)
    request = sample("Анна Ивановна Седова родилась.")
    result = provider.extract(request)
    assert result.reviews[0].status == "partial"
    assert result.reviews[0].semantic_window.v4_pause == "context_limit"
    assert provider.extract(request).reviews == result.reviews


def test_resume_v4_specialties_with_verified_evidence(tmp_path):
    cfg = config(tmp_path / "db", 1, max_calls=2)
    text = (
        "Ирина Игоревна Зимина в 1950 году зарегистрировала брак с Олегом Львовичем Орловым. "
        "Полная дата регистрации — 6 октября 1950 года. После регистрации Ирина приняла "
        "фамилию Орлова. Нина Олеговна Орлова родилась 19 ноября 1951 года, "
        "Пётр Олегович Орлов родился 8 марта 1957 года. Обоим детям в родительской строке "
        "прямо указаны Ирина Игоревна Орлова и Олег Львович Орлов."
    )
    calls = []
    replies = {
        "event": [["married_surname", "P01", "Орлова"]],
        "marriage": [["P01", "P02", "1950-10-06"]],
        "parent": [[p, c] for p in ("P05", "P06") for c in ("P03", "P04")],
    }

    def respond(_, body):
        kind = body["messages"][0]["content"].split()[1].rstrip(".")
        calls.append(kind)
        return completion(dict(rows=replies[kind]))

    provider = runtime(cfg, respond, review=0)
    provider.client.settings = provider.client.settings.model_copy(
        update={"semantic_version": "4.0"}
    )
    store = provider.semantic_store = Memory(cfg)
    with pytest.raises(ContinueSemantic):
        provider.extract(sample(text))
    assert calls == ["event", "marriage"]
    saved = store.update(store.key, lambda data: data["rows"]["0"]["output"])
    assert saved[0]["semantic_window"]["v4_pause"] == "window_limit"
    assert {f["predicate"] for f, _ in saved[2].values()} >= {"married_surname", "marriage_date"}
    result = provider.extract(sample(text))
    assert calls == ["event", "marriage", "parent"]
    assert result.reviews[0].status == "completed"
    assert result.reviews[0].semantic_window.v4_counts["restored"] == 2
    assert set(saved[2]) <= {f.id for f in result.facts}
    assert sum(f.predicate == "parent" for f in result.facts) == 4


def test_repeated_families_independent_public_score(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from measure_semantic_v4 import family_fixture
    from verify_semantic_v4 import evaluate

    request, gold = family_fixture(2, 1281)
    result, calls, _ = execute(tmp_path, request.text)
    assert not calls
    metrics = evaluate(result, gold)
    assert not metrics["discrepancies"]
    assert metrics["by_type"]["spouse"]["tp"] == 2
    assert metrics["by_type"]["parent"]["tp"] == 8
    assert not metrics["homonym_merges"]


def test_one_confirmed_shared_event_needs_no_repair(tmp_path):
    text = "Иван Петрович Громов и Любовь Николаевна Громова состояли в браке. Они развелись 1 мая 2011 года."
    result, calls, _ = execute(tmp_path, text)
    assert len(calls) <= 1
    assert not any(f.predicate == "birth_date" for f in result.facts)


def test_explicit_adoption_survives_biological_denial(tmp_path):
    from genealogy_matching.relationships import context_from_extraction, extract_direct_evidence

    text = (
        "Иван Петрович Громов усыновил Петра Львовича Орлова. "
        "Иван Петрович Громов не был биологическим отцом Петра Львовича Орлова."
    )
    result, _, _ = execute(tmp_path, text)
    assert [f.predicate for f in result.facts] == ["adoptive_parent"]
    context = context_from_extraction(result)
    relations = extract_direct_evidence(context).proposals
    assert [edge.relationship.kind for edge in relations] == ["adoptive_parent"]


def test_affirmed_biological_role(tmp_path):
    result, _, _ = execute(
        tmp_path, "Егор Павлович Громов — биологический отец Ивана Егоровича Громова."
    )
    assert [fact.predicate for fact in result.facts] == ["biological_parent"]


def test_divorce_is_bound_to_the_preceding_marriage(tmp_path):
    from genealogy_matching.relationships import context_from_extraction, extract_direct_evidence

    text = (
        "Андрей Петрович Громов и Анна Ильинична Орлова поженились. Они развелись 1 мая 2001 года."
    )
    result, _, _ = execute(tmp_path, text)
    assert {"spouse", "divorce", "divorce_date"} == {f.predicate for f in result.facts}
    proposals = extract_direct_evidence(context_from_extraction(result)).proposals
    assert [edge.relationship.marital_status for edge in proposals] == ["former"]


def test_denial_applies_to_inflected_names(tmp_path):
    text = (
        "Иван Петрович Громов — отец Анны Ивановны Громовой. "
        "Анна Ивановна Громова не дочь Ивана Петровича Громова."
    )
    result, _, _ = execute(tmp_path, text)
    assert not any(f.predicate == "parent" for f in result.facts)
