"""A permissive neural vote must never override a local source correction."""

import pytest
from test_semantic_coverage import (
    CASES,
    CHANGE,
    CHILD,
    FATHER,
    MOTHER,
    UNION,
    P,
    published,
)
from test_semantic_v42 import accept, exercise


def facts(path, text):
    result = exercise(path, text, accept)
    return list(published(result))


@pytest.mark.parametrize(
    "case,tail",
    [
        ("register", "Указанный отец — только крёстный отец."),
        ("fields", "Отец относится к другому ребёнку."),
        ("register", "Он не является отцом ребёнка."),
        ("register", "Отец указан ошибочно."),
        ("register", f"{FATHER} не отец Лидии Валерьевны Крыловой."),
    ],
)
def test_only_father_corrected(tmp_path, case, tail):
    got = facts(tmp_path, CASES[case][0] + " " + tail)
    assert got == [(P, CHILD, MOTHER)]


@pytest.mark.parametrize(
    "case,tail",
    [
        ("pair", "На самом деле они не супруги."),
        ("pair", "Их брак не был заключён."),
        ("pair", "Запись о браке ошибочна."),
        ("control", "Они никогда не состояли в браке."),
        ("passive", "Удочерения не было."),
        ("son", "В действительности он не был усыновлён."),
        ("joint", "Позже уточнили, что удочерение не состоялось."),
        ("passive", "Сведения об удочерении опровергнуты."),
        ("passive", "Удочерение лишь планировалось."),
        ("parent_first", "Это была крёстная мать."),
    ],
)
def test_correction_overrides_votes(tmp_path, case, tail):
    assert not facts(tmp_path, CASES[case][0] + " " + tail)


@pytest.mark.parametrize(
    "tail",
    [
        "Однако развод не состоялся.",
        "Они так и не развелись.",
        "Их брак не расторгнут.",
        "Сведения о разводе ошибочны.",
        "Расторжения брака не было.",
    ],
)
def test_divorce_correction_keeps_union(tmp_path, tail):
    assert facts(tmp_path, CASES["divorce"][0] + " " + tail) == UNION


@pytest.mark.parametrize(
    "case,tail",
    [
        ("register", "Отец не служил в армии."),
        ("register", "Дата рождения матери не указана."),
        ("register", "У другого ребёнка отец не указан."),
        ("register", "Андрей Борисович Ветров не был её отцом."),
        ("passive", "Дату удочерения не указали."),
        ("passive", "Развода не было."),
        ("pair", "Они не были родителями."),
        ("pair", "Их дети не состояли в браке."),
        ("divorce", "Развод другой пары не состоялся."),
        ("divorce", "Свидетельство о разводе не сохранилось."),
    ],
)
def test_unrelated_context(tmp_path, case, tail):
    source, _, _, expected = CASES[case]
    assert sorted(facts(tmp_path, source + " " + tail)) == sorted(expected)


@pytest.mark.parametrize("word", ["Мужа", "Супруга", "Матери", "Отца", "Родителей", "Жены"])
@pytest.mark.parametrize("prefix", ["После заключения брака ", ""])
def test_role_is_not_surname(tmp_path, word, prefix):
    assert not facts(tmp_path, f"{prefix}{MOTHER} взяла фамилию {word}.")


@pytest.mark.parametrize("word", ["Мужевская", "Материна", "Отцова"])
def test_real_surname(tmp_path, word):
    assert facts(tmp_path, CHANGE.replace("Крылова", word)) == [("married_surname", word)]


@pytest.mark.parametrize(
    "case,tail",
    [
        ("register", "Мать не была учительницей."),
        ("register", "Отец никогда не работал в банке."),
        ("pair", "У супругов не было детей."),
        ("pair", "Муж не был свидетелем."),
        ("passive", "После удочерения она не была в Москве."),
        ("divorce", "После развода они не состояли в новом браке."),
        ("register", "Крёстный отец не указан."),
    ],
)
def test_denial_has_different_predicate(tmp_path, case, tail):
    source, _, _, expected = CASES[case]
    assert sorted(facts(tmp_path, source + " " + tail)) == sorted(expected)


@pytest.mark.parametrize(
    "case,tail",
    [
        ("passive", "Удочерение не оформлялось."),
        ("register", "Эта запись относится к другому ребёнку."),
        ("pair", "Брак между ними так и не заключали."),
        ("pair", "Брак не заключался, это лишь свидетели."),
    ],
)
def test_denied_event(tmp_path, case, tail):
    assert not facts(tmp_path, CASES[case][0] + " " + tail)


@pytest.mark.parametrize(
    "case,tail",
    [
        ("passive", " Удочерения не было."),
        ("pair", " Брак не заключался."),
        ("divorce", " Развод не состоялся."),
    ],
)
def test_source_check_is_reapplied_to_exact_evidence(case, tail):
    from genealogy_extraction.semantic_v4 import analyze
    from genealogy_extraction.semantic_v41 import checked_extra, selected_records

    text = CASES[case][0] + tail
    records = analyze(text, 7)
    rec = records[0]
    rows = [row for row in rec.review_bindings if case != "divorce" or row[0].startswith("divorce")]
    assert len(rows) == (2 if case == "divorce" else 1)
    for row in rows:
        assert checked_extra(text, rec, 0, len(text), row) is None
        with pytest.raises(ValueError):
            selected_records(text, records, [], [row], (0, len(text)))


def test_clipped_model_quote(tmp_path):
    from test_semantic_coverage import LINK, ONE, replay

    initial = {"additional_facts": [["parent", "P01", "P02", None, LINK]]}
    result, _ = replay(tmp_path, (LINK + " Он был лишь крёстным отцом.", initial, ONE, []))
    assert not result.facts


@pytest.mark.parametrize(
    "case",
    ["register", "fields", "apposition", "child_first", "biological", "birth", "passive", "joint"],
)
def test_direction_and_type_independent_of_quote_width(case):
    from genealogy_extraction.semantic_evidence42 import valid_scope
    from genealogy_extraction.semantic_v4 import analyze
    from genealogy_extraction.semantic_v41 import checked_extra

    text = CASES[case][0]
    rec = analyze(text, 7)[0]
    assert rec.review_bindings
    for kind, a, b, _, s, e in rec.review_bindings:
        other = "parent" if kind != "parent" else "adoptive_parent"
        mentions = [m for m in rec.mentions if m.ref in {a, b}]
        for lo, hi in [(s, e), (mentions[0].start, mentions[-1].end)]:
            for k, x, y in [(kind, b, a), (other, a, b)]:
                row = (k, x, y, None, lo, hi)
                assert not valid_scope(text, rec, row)
                assert checked_extra(text, rec, 0, len(text), row) is None


def test_bad_model_direction_cannot_displace_source_roles(tmp_path):
    from test_semantic_coverage import TWO, replay

    text, _, _, expected = CASES["fields"]
    initial = {"additional_facts": [["parent", "P03", "P02", None, text]]}
    result, _ = replay(tmp_path, (text, initial, TWO, []))
    assert sorted(published(result)) == sorted(expected)


@pytest.mark.parametrize(
    "case,tail,expected",
    [
        (
            "register",
            "Документы изучили повторно. Экспертиза установила отсутствие отцовства.",
            [(P, CHILD, MOTHER)],
        ),
        (
            "register",
            "В деле есть помета. В документе сказано, что он не является отцом.",
            [(P, CHILD, MOTHER)],
        ),
        (
            "register",
            "Архив прислал ответ. Его проверили. Отцовство опровергнуто.",
            [(P, CHILD, MOTHER)],
        ),
        (
            "register",
            "Документ подтверждает, что указанная мать не была матерью ребёнка.",
            [(P, CHILD, FATHER)],
        ),
        ("pair", "Сохранилась копия. В документе отмечено, что брак не заключался.", []),
        ("pair", "Справка подтверждает отсутствие брака между ними.", []),
        ("divorce", "Документ подтверждает отсутствие факта развода.", UNION),
        ("divorce", "Дата не указана. В материалах есть уточнение. Развода не было.", UNION),
        ("passive", "Дело пересмотрели. Согласно документу, удочерения не было.", []),
        ("joint", "Документ подтверждает отсутствие удочерения.", []),
        ("son", "Копию проверили. Факт усыновления опровергнут.", []),
    ],
)
def test_scoped_delayed_correction(tmp_path, case, tail, expected):
    assert sorted(facts(tmp_path, CASES[case][0] + " " + tail)) == sorted(expected)


@pytest.mark.parametrize(
    "case,tail",
    [
        ("register", "Отец не состоял в партии."),
        ("register", "Отец ошибочно указал адрес."),
        ("register", "Отец не был опекуном сына."),
        ("register", "Отец не был зарегистрирован по месту жительства."),
        ("register", "Отец ошибся в адресе."),
        ("register", "В адресе отца обнаружена ошибка."),
        ("register", "Отец также являлся опекуном."),
        ("register", "Отец не был опекуном."),
        ("register", "Отец назначен опекуном племянника."),
        ("register", "Отсутствует документ об отцовстве."),
        ("register", "В деле нет подтверждения отцовства."),
        ("register", "Сведения уточнили. В другой семье он не был отцом."),
        ("register", "Запись продолжил Андрей Ильич Сорокин. Он не был отцом."),
        ("register", "\n\nОтцовство опровергнуто."),
        ("passive", "Установлено отсутствие свидетельства об удочерении."),
        ("son", "Справки об усыновлении не было."),
        ("divorce", "В деле нет документа о разводе."),
        ("divorce", "Копия свидетельства о разводе ошибочна."),
        ("pair", "Свидетельство о браке не зарегистрировано в архиве."),
        ("pair", "Далее указаны другие супруги. Брака не было."),
    ],
)
def test_other_predicate_or_record(tmp_path, case, tail):
    text, _, _, expected = CASES[case]
    assert sorted(facts(tmp_path, text + " " + tail)) == sorted(expected)


@pytest.mark.parametrize(
    "case,subject,predicate,aux,remaining",
    [
        ("divorce", "Брак", "расторгнут", "был", UNION),
        ("divorce", "Развод", "оформлен", "был", UNION),
        ("formal", "Развод", "зарегистрирован", "был", UNION),
        ("register", "Он её", "отцом", "был", [(P, CHILD, MOTHER)]),
        ("register", "Она её", "матерью", "была", [(P, CHILD, FATHER)]),
        ("pair", "Брак", "заключён", "был", []),
        ("pair", "Они", "супругами", "были", []),
        ("passive", "Удочерение", "произведено", "было", []),
        ("son", "Усыновление", "оформлено", "было", []),
        ("son", "Он", "усыновлён", "был", []),
    ],
)
@pytest.mark.parametrize("inverted", [False, True])
@pytest.mark.parametrize("negative", [False, True])
def test_predicate_order(tmp_path, case, subject, predicate, aux, remaining, inverted, negative):
    text, _, _, expected = CASES[case]
    verb = ("не " if negative else "") + aux
    phrase = f"{predicate} {verb}" if inverted else f"{verb} {predicate}"
    assert sorted(facts(tmp_path, f"{text} {subject} {phrase}.")) == sorted(
        remaining if negative else expected
    )


@pytest.mark.parametrize(
    "case,tail",
    [
        ("register", "Отец зарегистрирован не был."),
        ("register", "С отцом не был знаком."),
        ("pair", "В браке не были счастливы."),
        ("register", "Её отец не был членом общества."),
        ("passive", "Документ об удочерении оформлен не был."),
        ("divorce", "Дубликат свидетельства о разводе выдан не был."),
        ("pair", "Супруг в городе зарегистрирован не был."),
    ],
)
def test_inversion_other_predicate(tmp_path, case, tail):
    text, _, _, expected = CASES[case]
    assert sorted(facts(tmp_path, text + " " + tail)) == sorted(expected)
