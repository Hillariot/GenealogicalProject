"""Experimental neural-primary contract; fixed HTTP replies, not model accuracy."""

from collections import Counter

import pytest
from genealogy_extraction.semantic import rebuild
from test_semantic import completion, sample
from test_semantic_coverage import published
from test_semantic_resume import Memory
from test_semantic_scheduler import config, runtime
from test_semantic_v42 import packet

P = "parent"
A = "adoptive_parent"
F = "Первой из дочерей Василия Сорокина в семейной книге названа Нина Сорокина."
F_PARENTS = [(P, "Нина Сорокина", "Василия Сорокина")]
WEDDING = "Брачный союз между Анастасией Орловой и Павлом Даниловым был заключён в приходе."


def run(
    tmp_path,
    text,
    rows=(),
    primary_vote="confirmed",
    review_vote="confirmed",
    *,
    version="4.3",
    review=10,
    store=None,
    **options,
):
    calls = []

    def answer(_, body):
        data = packet(body)
        candidates = list(data["candidates"])
        calls.append(data)
        for name, lo, hi in data["persons"].values():
            assert data["text"][lo:hi] == name
        if "additional_facts" in body["response_format"]["schema"]["properties"]:
            by_name = {v[0]: k for k, v in data["persons"].items()}
            proposals = [
                dict(k=k, a=by_name.get(a, a), b=by_name.get(b, b), v=None, q=q)
                for k, a, b, q in rows
            ]
            return completion({primary_vote: candidates, "additional_facts": proposals})
        is_reviewer = any(
            "Ты независимый проверяющий" in m["content"] or "Независимо перепроверь" in m["content"]
            for m in body["messages"]
        )
        return completion({review_vote if is_reviewer else primary_vote: candidates})

    cfg = config(tmp_path / "db", 1, **options)
    worker = runtime(cfg, answer, review=review, tokenize=lambda _: 120)
    worker.client.settings = worker.client.settings.model_copy(update={"semantic_version": version})
    worker.semantic_store = store or Memory(cfg)
    return worker.extract(sample(text)), calls


def checked(result, facts):
    assert Counter(published(result)) == Counter(facts)
    for fact in result.facts:
        assert fact.source_refs[0].quote in result.request.text
    assert set(rebuild(result.request, [r.semantic_window for r in result.reviews])[1]) == {
        f.id for f in result.facts
    }


def test_model_discovers_non_template_parent_and_reviewer_decides(tmp_path):
    row = (P, "Василия Сорокина", "Нина Сорокина", F)
    (tmp_path / "old").mkdir()
    old, _ = run(tmp_path / "old", F, [row], version="4.2")
    assert not old.facts
    result, calls = run(tmp_path, F, [row])
    checked(result, F_PARENTS)
    assert len(calls) == 2 and not calls[0]["candidates"] and list(calls[1]["candidates"]) == ["A1"]
    assert result.diagnostics.semantic_stages["semantic_43"]["neural_relation_reviewed"] == 1
    assert result.reviews[0].semantic_window.v4_revision == 8
    state = result.reviews[0].semantic_window
    assert state.v4_relation_reviews == state.v4_evidence
    assert not run(tmp_path, F)[1]  # resume without generation, exactly same result
    state.v4_relation_reviews.clear()
    with pytest.raises(ValueError, match="independent review"):
        rebuild(result.request, [state])


def test_non_template_spouse(tmp_path):
    result, calls = run(
        tmp_path, WEDDING, [("spouse", "Анастасией Орловой", "Павлом Даниловым", WEDDING)]
    )
    checked(result, [("spouse", "Анастасией Орловой", "Павлом Даниловым")])
    assert len(calls) == 2


@pytest.mark.parametrize("review_vote", ["rejected", "uncertain"])
def test_independent_reviewer_veto(tmp_path, review_vote):
    result, calls = run(
        tmp_path, F, [(P, "Василия Сорокина", "Нина Сорокина", F)], review_vote=review_vote
    )
    checked(result, [])
    assert len(calls) == 2


@pytest.mark.parametrize(
    "primary_vote,review_vote,expected",
    [
        ("confirmed", "confirmed", 1),
        ("confirmed", "rejected", 0),
        ("confirmed", "uncertain", 0),
        ("rejected", "confirmed", 0),
        ("uncertain", "confirmed", 0),
    ],
)
def test_cpu_hint_never_publishes_without_two_affirmations(
    tmp_path, primary_vote, review_vote, expected
):
    text = "Сергей Павлович Иванов был отцом Марии Сергеевны Ивановой."
    result, calls = run(tmp_path, text, primary_vote=primary_vote, review_vote=review_vote)
    assert len(result.facts) == expected
    assert not calls[0]["candidates"]  # free discovery before any CPU hypothesis
    assert len(calls) == (3 if primary_vote == "confirmed" else 2)


@pytest.mark.parametrize(
    "text,row",
    [
        (
            "Игорь Петухов был свидетелем на свадьбе Веры Рябовой.",
            ("spouse", "Игорь Петухов", "Веры Рябовой"),
        ),
        ("Олег — сосед Анны.", (P, "Олег", "Анны")),
        ("Борис был родным братом Ирины.", (P, "Борис", "Ирины")),
        ("Михаил был дедушкой Павла.", (P, "Михаил", "Павла")),
        ("Роман и Инна.", ("spouse", "Роман", "Инна")),
        ("Роман. Инна.", (P, "Роман", "Инна")),
        ("Олег. Инна не его дочь.", (P, "Олег", "Инна")),
        ("Борис. Её дети: Ольга и Павел.", (P, "Борис", "Павел")),
        ("Инна. Его родители: Игорь и Анна.", (P, "Игорь", "Инна")),
        ("Олег был отцом Лидии.", (P, "Лидии", "Олег")),
        ("Олег усыновил Лилию.", (P, "Олег", "Лилию")),
        ("Игорь был назван биологическим отцом Анны.", (P, "Игорь", "Анны")),
        ("Олег был отцом Лидии.", ("spouse", "Олег", "Лидии")),
        ("Лидия и Олег поженились.", (P, "Олег", "Лидия")),
        ("Олег был отцом Лидии.", (A, "Олег", "Лидии")),
        ("Олег был отцом Лидии? Нет.", (P, "Олег", "Лидии")),
        ("Олег был отцом Лидии.", (P, "P99", "Лидии")),
    ],
)
def test_model_cannot_override_exact_scope_or_contradictions(tmp_path, text, row):
    result, _ = run(tmp_path, text, [(*row, text)], primary_vote="uncertain")
    checked(result, [])


def test_no_reviewer_no_relation(tmp_path):
    result, calls = run(tmp_path, F, [(P, "Василия Сорокина", "Нина Сорокина", F)], review=0)
    checked(result, [])
    assert len(calls) == 1


def test_bounded_short_name_index_not_tied_to_kinship_cue(tmp_path):
    text = "Память: Вера и Лев."
    result, calls = run(tmp_path, text)
    assert {v[0] for v in calls[0]["persons"].values()} >= {"Вера", "Лев"}
    checked(result, [])


def test_discovery_truncation_splits_only_unfinished_window(tmp_path):
    text = F + " " + WEDDING
    calls = []

    def generate(_, body):
        data = packet(body)
        discovery = "additional_facts" in body["response_format"]["schema"]["properties"]
        calls.append((discovery, data["text"]))
        if len(calls) == 1:
            return completion('{"confirmed":[],"additional_facts":[', "length")
        if discovery:
            refs = {v[0]: k for k, v in data["persons"].items()}
            if F in data["text"]:
                row = dict(k=P, a=refs["Василия Сорокина"], b=refs["Нина Сорокина"], v=None, q=F)
            else:
                assert WEDDING in data["text"]
                row = dict(
                    k="spouse",
                    a=refs["Анастасией Орловой"],
                    b=refs["Павлом Даниловым"],
                    v=None,
                    q=WEDDING,
                )
            return completion(dict(confirmed=list(data["candidates"]), additional_facts=[row]))
        return completion(dict(confirmed=list(data["candidates"])))

    cfg = config(tmp_path / "db", 1)
    db = Memory(cfg)

    def process():
        worker = runtime(cfg, generate, review=10, tokenize=lambda _: 120)
        worker.client.settings = worker.client.settings.model_copy(
            update={"semantic_version": "4.3"}
        )
        worker.semantic_store = db
        return worker.extract(sample(text))

    result = process()
    checked(result, F_PARENTS + [("spouse", "Анастасией Орловой", "Павлом Даниловым")])
    assert len(calls) == 5 and sum(a for a, _ in calls) == 3
    checked(process(), list(published(result)))
    assert len(calls) == 5


def test_safe_split_does_not_detach_pronominal_list():
    from genealogy_extraction.semantic import Window
    from genealogy_extraction.semantic_v4 import neural_split

    text = "Борис. Его дети: Ольга и Павел."
    assert not neural_split(text, Window(0, len(text)))


def test_untrusted_participant_shape_cannot_crash_or_authorize(tmp_path):
    calls = []

    def generate(_, body):
        data = packet(body)
        calls.append(data)
        return completion(
            dict(confirmed=[], additional_facts=[dict(k=P, a=["P01"], b="P02", v=None, q=F)])
        )

    cfg = config(tmp_path / "db", 1)
    worker = runtime(cfg, generate, review=10, tokenize=lambda _: 120)
    worker.client.settings = worker.client.settings.model_copy(update={"semantic_version": "4.3"})
    worker.semantic_store = Memory(cfg)
    result = worker.extract(sample(F))
    assert not result.facts and len(calls) == 1
    assert result.diagnostics.semantic_stages["semantic_43"]["invalid_address"] == 1


def test_neural_discovers_short_non_template_colloquial_union(tmp_path):
    text = "Сергей и Ольга расписались."
    result, calls = run(tmp_path, text, [("spouse", "Сергей", "Ольга", text)])
    checked(result, [("spouse", "Ольга", "Сергей")])
    assert len(calls) == 2 and not calls[0]["candidates"]


@pytest.mark.parametrize(
    "text,kind,a,b",
    [
        ("Сергей — однофамилец Ольги.", P, "Сергей", "Ольги"),
        ("Ольгу называли однофамилицей Сергея.", P, "Сергея", "Ольгу"),
        ("Сергей и Ольга были тёзками.", "spouse", "Сергей", "Ольга"),
        ("Сергей и Ольга были в гостях у семьи.", P, "Сергей", "Ольга"),
        ("Ольга и Сергей были членами одной семьи.", "spouse", "Ольга", "Сергей"),
        ("Сергей и Ольга оказались родственниками.", P, "Сергей", "Ольга"),
        ("Сергей и Ольга жили вместе.", P, "Сергей", "Ольга"),
        ("Сергей только притворялся отцом Ольги.", P, "Сергей", "Ольги"),
        ("Ольга притворялась матерью Сергея.", P, "Ольга", "Сергея"),
        ("Сергей выдавал себя за отца Ольги.", P, "Сергей", "Ольги"),
        ("Сергей изображал отца Ольги.", P, "Сергей", "Ольги"),
        ("Сергей и Ольга были помолвлены.", "spouse", "Сергей", "Ольга"),
        ("Сергей был обручён с Ольгой.", "spouse", "Сергей", "Ольгой"),
        ("Ольга была невестой Сергея.", "spouse", "Ольга", "Сергея"),
        ("Сергей был сожителем Ольги.", "spouse", "Сергей", "Ольги"),
    ],
)
def test_double_confirmation_cannot_override_distinct_role_or_status(tmp_path, text, kind, a, b):
    result, _ = run(tmp_path, text, [(kind, a, b, text)])
    checked(result, [])


@pytest.mark.parametrize(
    "text,kind,a,b,expected",
    [
        ("Сергей называл Ольгу своей дочерью.", P, "Сергей", "Ольгу", (P, "Ольгу", "Сергей")),
        ("Сергей приходился Ольге родителем.", P, "Сергей", "Ольге", (P, "Ольге", "Сергей")),
        ("Сергей и Ольга расписались.", "spouse", "Сергей", "Ольга", ("spouse", "Ольга", "Сергей")),
        (
            "Ольга и Сергей стали мужем и женой.",
            "spouse",
            "Ольга",
            "Сергей",
            ("spouse", "Ольга", "Сергей"),
        ),
    ],
)
def test_distinct_role_controls_do_not_replace_neural_meaning(tmp_path, text, kind, a, b, expected):
    result, calls = run(tmp_path, text, [(kind, a, b, text)])
    checked(result, [expected])
    assert not calls[0]["candidates"]


@pytest.mark.parametrize(
    "text,kind,a,b,quote,expected",
    [
        (
            "Сергей был отцом Ольги, они жили вместе.",
            P,
            "Сергей",
            "Ольги",
            "Сергей был отцом Ольги",
            (P, "Ольги", "Сергей"),
        ),
        (
            "Сергей и Ольга расписались; до этого были помолвлены.",
            "spouse",
            "Сергей",
            "Ольга",
            "Сергей и Ольга расписались",
            ("spouse", "Ольга", "Сергей"),
        ),
        (
            "Сергей и Ольга были помолвлены, затем поженились.",
            "spouse",
            "Сергей",
            "Ольга",
            None,
            ("spouse", "Ольга", "Сергей"),
        ),
    ],
)
def test_separate_completed_assertion_survives_other_status(
    tmp_path, text, kind, a, b, quote, expected
):
    result, _ = run(tmp_path, text, [(kind, a, b, quote or text)])
    checked(result, [expected])


def test_nonfinal_status_not_authorized_by_clipped_evidence(tmp_path):
    text = "Сергей и Ольга были помолвлены, затем поженились."
    result, _ = run(
        tmp_path, text, [("spouse", "Сергей", "Ольга", "Сергей и Ольга были помолвлены")]
    )
    checked(result, [])
