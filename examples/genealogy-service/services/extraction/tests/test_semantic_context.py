"""Context addresses with independent source gold."""

from genealogy_extraction.semantic_wire import normalize
from test_semantic import completion, extractor, sample
from test_semantic_identity_v337 import named


def test_context_namesakes():
    text = "Иван Сергеевич Орлов — сын Сергея Ивановича Орлова. Иван Сергеевич Орлов — сын Петра Львовича Орлова."
    answer = named(parents=[["#2:1", "#2:2"], ["#1:1", "#1:2"]])
    provider, calls = extractor(lambda _: completion(answer))
    result = provider.extract(sample(text))
    assert len(result.mentions) == 4
    assert len([f for f in result.facts if f.predicate == "parent"]) == 2
    assert len(calls) == 1


def test_out_of_range():
    data, _, issues = normalize(named(parents=[["#3:1", "#1:1"]]), "Иван Сергеевич Орлов.")
    assert not data.parents and issues


def test_collective():
    text = "Пётр Иванович Орлов и Мария Львовна Орлова поженились. Их сын Антон Петрович Орлов. Их дочь Ирина Петровна Орлова."
    answer = named(
        [["#1:1", None, None], ["#1:2", None, None], ["#2:2", None, None], ["#3:2", None, None]]
    )
    provider, _ = extractor(lambda _: completion(answer))
    result = provider.extract(sample(text))
    assert len([f for f in result.facts if f.predicate == "parent"]) == 4


def test_automatic_repair_and_progress(tmp_path):
    from test_semantic_resume import Memory
    from test_semantic_scheduler import config, runtime

    text = "Иван Сергеевич Орлов — сын Сергея Ивановича Орлова."
    answers = iter(
        [
            named([["#1:1", None, None]], parents=[["#1:1", "#1:9"]]),
            named(parents=[["#1:1", "#1:2"]]),
        ]
    )
    cfg = config(tmp_path / "db", 1, max_calls=2)
    provider = runtime(cfg, lambda *_: completion(next(answers)), review=0)
    provider.semantic_store = Memory(cfg)
    result = provider.extract(sample(text))
    assert result.diagnostics.total_generation_calls == 2
    assert result.diagnostics.semantic_stages["coverage"]["verified_chars"] == len(text)
    assert [f.predicate for f in result.facts] == ["parent"]


def test_false_dates_and_denial():
    text = "19 августа 1989 года Иван Сергеевич Орлов и Мария Львовна Орлова поженились. Иван Сергеевич Орлов не был отцом Ирины Ивановны Орловой."
    answer = named(
        [["#1:1", "1989-08-19", None]],
        marriages=[["#1:1", "#1:2", "1989-08-19"]],
        parents=[["#2:2", "#1:1"]],
    )
    provider, _ = extractor(lambda _: completion(answer))
    result = provider.extract(sample(text))
    assert {f.predicate for f in result.facts} == {"marriage_date", "spouse"}
    assert result.diagnostics.semantic_stages["coverage"]["unconfirmed_claims"] >= 2


def test_budget_partial(tmp_path):
    from test_semantic_resume import Memory
    from test_semantic_scheduler import config, runtime

    text = "Иван Сергеевич Орлов — сын Сергея Ивановича Орлова."
    cfg = config(tmp_path / "db", 1, max_calls=1)
    provider = runtime(
        cfg,
        lambda *_: completion(named([["#1:1", None, None]], parents=[["#1:1", "#1:9"]])),
        review=0,
    )
    provider.semantic_store = Memory(cfg)
    result = provider.extract(sample(text))
    progress = result.diagnostics.semantic_stages["coverage"]
    assert progress["submitted_chars"] == progress["analyzed_chars"] == len(text)
    assert progress["verified_chars"] == 0 and progress["unfinished_windows"] == 1
    assert result.diagnostics.total_generation_calls == 1


def family_case():

    text = (
        "17 марта 1922 года Пётр Иванович Орлов и Мария Львовна Орлова обвенчались. "
        "Их сын Антон Петрович Орлов. Их дочь Ирина Петровна Орлова. "
        "19 августа 1989 года Олег Иванович Симонов и Дарья Львовна Симонова обвенчались. "
        "Их дочь Анна Олеговна Симонова. Их сын Максим Олегович Симонов."
    ).ljust(1281)
    names = [
        "Пётр Иванович Орлов",
        "Мария Львовна Орлова",
        "Антон Петрович Орлов",
        "Ирина Петровна Орлова",
        "Олег Иванович Симонов",
        "Дарья Львовна Симонова",
        "Анна Олеговна Симонова",
        "Максим Олегович Симонов",
    ]
    gold = dict(
        people=[[name, None, None] for name in names],
        parents=[[3, 1], [3, 2], [4, 1], [4, 2], [7, 5], [7, 6], [8, 5], [8, 6]],
        marriages=[[1, 2, "1922-03-17"], [5, 6, "1989-08-19"]],
        surname_changes=[],
        text=text,
    )
    # No model relationship proposals. The verifier must prove every edge.
    answer = named(
        [
            [ref, None, None]
            for ref in ("#1:1", "#1:2", "#2:2", "#3:2", "#4:1", "#4:2", "#5:2", "#6:2")
        ]
    )
    return text, gold, answer


def test_independent_family_gold():
    from genealogy_extraction.semantic_benchmark import Rows, score, score_graph

    text, gold, answer = family_case()
    provider, calls = extractor(lambda _: completion(answer))
    result = provider.extract(sample(text))
    assert len(calls) == 1
    rows = Rows()
    rows.projected(result)
    for metrics in (score(rows, gold)["categories"], score_graph(result, gold)["graph"]):
        assert all(m["fp"] == m["fn"] == 0 for m in metrics.values())
    assert sum(f.predicate == "parent" for f in result.facts) == 8
    assert sum(f.predicate == "spouse" for f in result.facts) == 2


def test_ambiguous_context_is_terminal_and_replays(tmp_path):
    from test_semantic_resume import Memory
    from test_semantic_scheduler import config, runtime

    cfg = config(tmp_path / "db", 1, max_calls=5)
    store = Memory(cfg)
    text = "Иван Петрович Орлов родился 1 мая 1900 года. Другой Иван Петрович Орлов родился 1 мая 1900 года. Ирина Петровна Орлова — дочь одного из них."
    answer = named(
        [["#1:1", None, None], ["#2:1", None, None], ["#3:1", None, None]],
        parents=[["#3:1", "Иван Петрович Орлов"]],
    )
    calls = []

    def respond(*_):
        calls.append(True)
        return completion(answer)

    for _ in range(2):
        provider = runtime(cfg, respond, review=0)
        provider.semantic_store = store
        result = provider.extract(sample(text))
        assert not any(f.predicate == "parent" for f in result.facts)
        assert len(result.mentions) == 3
    assert len(calls) == 1


def test_index_references_are_source_relative():
    from genealogy_extraction.semantic_context import indexed_source

    text = "Иван Петрович Орлов — сын Сергея Ивановича Орлова. Другой Иван Петрович Орлов — сын Ильи Никитича Орлова."
    assert "Иван Петрович Орлов #1:1 #2:1" in indexed_source(text)
    answer, _, issues = normalize(
        named(parents=[["#2:Иван Петрович Орлов", "#2:2"], ["#1:1", "#1:2"]]), text
    )
    assert not issues
    assert [text[slice(*answer.anchors[str(code)])] for code, *_ in answer.people] == [
        "Иван Петрович Орлов",
        "Ильи Никитича Орлова",
        "Иван Петрович Орлов",
        "Сергея Ивановича Орлова",
    ]
    assert answer.parents == [[1, 2], [3, 4]]


def test_failed_repair_is_bounded_and_preserves_partial(tmp_path):
    from test_semantic_resume import Memory
    from test_semantic_scheduler import config, runtime

    text = "Лев Петрович Громов — сын Петра Львовича Громова."
    cfg = config(tmp_path / "db", 1, max_calls=5)
    store = Memory(cfg)
    answer = named(parents=[["#1:1", "#1:2"], ["#1:1", "#9:1"]])
    calls = []

    def respond(*_):
        calls.append(True)
        return completion(answer)

    for _ in range(2):
        provider = runtime(cfg, respond, review=0)
        provider.semantic_store = store
        result = provider.extract(sample(text))
        assert [f.predicate for f in result.facts] == ["parent"]
        assert result.diagnostics.semantic_stages["coverage"]["unfinished_windows"] == 1
    assert len(calls) == 2


def test_five_context_references_and_reordered_model_rows():
    text = (
        "Антон Петрович Орлов — сын Петра Ивановича Орлова. "
        "Антон Петрович Орлов — сын Петра Сергеевича Орлова. "
        "Антон Петрович Орлов — сын Петра Викторовича Орлова. "
        "Антон Петрович Орлов — сын Петра Олеговича Орлова. "
        "Антон Петрович Орлов — сын Петра Львовича Орлова."
    )
    pairs = [[f"#{i}:1", f"#{i}:2"] for i in [3, 5, 1, 4, 2]]
    provider, _ = extractor(lambda _: completion(named(parents=pairs)))
    result = provider.extract(sample(text))
    assert len(result.mentions) == 10
    by_id = {m.id: m for m in result.mentions}
    edges = [f for f in result.facts if f.predicate == "parent"]
    assert len(edges) == 5
    assert len({f.subject_id for f in edges}) == 5
    for fact in edges:
        child, parent = fact.depends_on_ids[1:]
        quote = fact.source_refs[0].quote
        assert by_id[child].name.value in quote and by_id[parent].name.value in quote
    assert result.diagnostics.semantic_stages["coverage"]["unfinished_windows"] == 0


def test_archival_date_cannot_identify_birth():
    text = "Архивная справка от 19 августа 1989 года о семье. Иван Петрович Громов — сын Петра Львовича Громова."
    provider, _ = extractor(
        lambda _: completion(named([["#2:1", "1989-08-19", None]], parents=[["#2:1", "#2:2"]]))
    )
    result = provider.extract(sample(text))
    assert [f.predicate for f in result.facts] == ["parent"]
    assert result.diagnostics.semantic_stages["coverage"]["unconfirmed_claims"] == 1


def test_repeated_same_and_different():
    name = "Антон Петрович Орлов"
    text = f"{name} родился 1 июля 1900 года. Тот же {name} — сын Петра Ивановича Орлова."
    provider, _ = extractor(
        lambda _: completion(named([["#1:1", "1900-07-01", None]], parents=[["#2:1", "#2:2"]]))
    )
    result = provider.extract(sample(text))
    assert len(result.mentions) == 2
    assert {f.predicate for f in result.facts} == {"birth_date", "parent"}
    assert len({f.subject_id for f in result.facts}) == 1
