from genealogy_matching.names import compare_names


def test_role_labelled_oblique_cases_do_not_replace_source_spellings():
    from genealogy_matching.models import NameParts

    a = "Павлом Николаевичем Орловым"
    b = "Павел Николаевич Орлов"
    result = compare_names(
        a,
        b,
        left_parts=NameParts(given_name="Павлом", patronymic="Николаевичем", surname="Орловым"),
        right_parts=NameParts(given_name="Павел", patronymic="Николаевич", surname="Орлов"),
    )
    for component in (result.given_name, result.patronymic, result.surname, result.full):
        assert component.kind == "tentative"
    assert result.full.left.original == a and result.full.right.original == b
    assert result.identity_status == "unassessed"


def test_aligned_initial_is_candidate_only():
    c = compare_names("А. П. Воронова", "Анна Петровна Воронова")
    assert c.full.kind == "abbreviation"
    assert c.identity_status == "unassessed"
    assert compare_names("Б. П. Воронова", "Анна Петровна Воронова").full.kind != "abbreviation"


def test_explicit_alias_requires_biography_and_does_not_override_conflicts():
    from genealogy_matching.ranking import compare_records
    from test_matching import codes, record

    a = record(
        "a",
        "Воронова Анна Петровна",
        (("maiden_surname", "Соколова"), ("birth_date", "1882-04-03")),
    )

    def with_original(f):
        return f.model_copy(
            update={"value": f.value.model_copy(update={"original": f.value.value})}
        )

    a = a.model_copy(
        update={
            "record": a.record.model_copy(
                update={"facts": tuple(with_original(f) for f in a.record.facts)}
            )
        }
    )
    b = record("b", "Соколова Анна Петровна", (("birth_date", "1882-04-03"),))
    different = record("c", "Соколова Анна Петровна", (("birth_date", "1890-01-02"),))
    unsupported = record("d", "Соколова Анна Петровна")
    assert "NAME_ATTESTED_SURNAME_HISTORY" in codes(compare_records(a, b))
    assert "NAME_ATTESTED_SURNAME_HISTORY" not in codes(compare_records(a, different))
    assert "NAME_ATTESTED_SURNAME_HISTORY" not in codes(compare_records(a, unsupported))
    assert compare_records(a, b).status == "proposed"
