"""Read-only catalogue over the existing matching projection; no new person inference."""

from sqlalchemy import JSON, Integer, String, and_, case, cast, column, func, literal, or_, select

from genealogy_api.models import MatchingPage, MatchingRecord, RelationProposal
from genealogy_api.service_errors import ServiceError

PLACES = ("birth_place", "residence", "residence_place", "location")
DATES = ("birth_date", "death_date", "document_date")
# PostgreSQL clusters using the C locale lower ASCII only. Translate Cyrillic
# explicitly so a Russian catalogue filter has the same semantics in those
# clusters as in SQLite and locale-aware PostgreSQL databases.
CYRILLIC_UPPER = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѢІѲѴ"


async def catalogue_query(
    session,
    q="",
    document_id=None,
    *,
    surname="",
    place="",
    period_from=None,
    period_to=None,
    confirmed=None,
    group_by="none",
):
    """Filter and order in SQL before LIMIT. JSON access supports SQLite and PostgreSQL."""
    if period_from and period_to and period_from > period_to:
        raise ServiceError(422, "Period start must precede its end")
    sqlite = session.bind.dialect.name == "sqlite"
    if sqlite:
        connection = await session.connection()
        await connection.run_sync(
            lambda conn: conn.connection.dbapi_connection.create_function(
                "catalogue_casefold",
                1,
                lambda value: value.casefold() if value else value,
                deterministic=True,
            )
        )

    def fold(expression):
        if sqlite:
            return func.catalogue_casefold(expression)
        return func.lower(func.translate(expression, CYRILLIC_UPPER, CYRILLIC_UPPER.lower()))

    prepared = MatchingRecord.prepared
    mention = prepared["record"]["mention"]
    # Do not guess surname by splitting a full name: only explicit Backend parts.
    family = fold(mention["parts"]["surname"].as_string())
    name = fold(mention["name"]["value"].as_string())
    raw_facts = prepared["record"]["facts"]
    facts = (
        (func.json_each(raw_facts) if sqlite else func.json_array_elements(raw_facts))
        .table_valued(
            column("value", JSON),
            joins_implicitly=True,
        )
        .alias("catalogue_fact")
    )
    fact = facts.c.value
    predicate = fact["predicate"].as_string()
    value = fact["value"]
    text = func.coalesce(value["value"].as_string(), value["original"].as_string(), "")

    def contains(expression, term):
        return fold(expression).contains(term.strip().casefold(), autoescape=True)

    def any_fact(condition):
        return (
            select(literal(1))
            .select_from(facts)
            .where(condition)
            .correlate(MatchingRecord)
            .exists()
        )

    def first_fact(expression, condition):
        return (
            select(func.min(expression))
            .select_from(facts)
            .where(condition)
            .correlate(MatchingRecord)
            .scalar_subquery()
        )

    def year(expression):
        head = func.substr(expression, 1, 4)
        valid = and_(
            *[func.substr(head, n, 1).in_(tuple("0123456789")) for n in range(1, 5)],
            or_(func.length(expression) == 4, func.substr(expression, 5, 1) == "-"),
            head != "0000",
        )
        return case((valid, cast(head, Integer)), else_=None)

    start = year(func.coalesce(value["earliest"].as_string(), value["value"].as_string()))
    end = year(func.coalesce(value["latest"].as_string(), value["value"].as_string()))
    known_date = and_(predicate.in_(DATES), start.is_not(None), end.is_not(None))
    known_place = and_(predicate.in_(PLACES), text != "")
    place_group = first_fact(fold(text), known_place)
    year_group = first_fact(start, known_date)
    century = year_group - (year_group % 100)
    has_relations = (
        select(literal(1))
        .where(
            RelationProposal.status == "confirmed",
            or_(
                RelationProposal.subject_id == MatchingRecord.mention_id,
                RelationProposal.object_id == MatchingRecord.mention_id,
            ),
        )
        .correlate(MatchingRecord)
        .exists()
    )
    group = {
        "surname": family,
        "place": place_group,
        "period": cast(century, String),
        "confirmed": case(
            (has_relations, "Есть подтверждённые связи"), else_="Нет подтверждённых связей"
        ),
    }.get(group_by, literal(""))
    query = select(
        MatchingRecord,
        family.label("surname"),
        has_relations.label("confirmed"),
        group.label("group"),
    ).join(
        MatchingPage,
        (MatchingPage.page_id == MatchingRecord.page_id)
        & (MatchingPage.extraction_id == MatchingRecord.extraction_id)
        & (MatchingPage.text_id == MatchingRecord.text_id),
    )
    if document_id:
        query = query.where(MatchingRecord.document_id == document_id)
    if q.strip():
        query = query.where(
            or_(
                contains(name, q),
                contains(mention["original_text"].as_string(), q),
                MatchingRecord.mention_id == q.strip(),
                any_fact(contains(text, q)),
            )
        )
    if surname.strip():
        query = query.where(contains(family, surname))
    if place.strip():
        query = query.where(any_fact(and_(known_place, contains(text, place))))
    if period_from or period_to:
        date_filter = known_date
        if period_from:
            date_filter = and_(date_filter, end >= period_from)
        if period_to:
            date_filter = and_(date_filter, start <= period_to)
        query = query.where(any_fact(date_filter))
    if confirmed is not None:
        query = query.where(has_relations if confirmed else ~has_relations)
    group_order = century if group_by == "period" else group
    return query, (
        group_order.is_(None),
        group_order,
        name.is_(None),
        name,
        MatchingRecord.mention_id,
    )
