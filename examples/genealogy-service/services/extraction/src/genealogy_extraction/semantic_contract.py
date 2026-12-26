"""Canonical checkpoint contract and named extraction prompt."""

import re
from typing import Annotated, Literal

from pydantic import (
    Field,
    StrictInt,
    StringConstraints,
    ValidationError,
    model_serializer,
    model_validator,
)
from pydantic_core import PydanticCustomError

from genealogy_extraction.core import Model
from genealogy_extraction.evidence_values import temporal_value

PROMPT = """
Проанализируй текст.

Извлеки всех людей, даты и места рождения,
родительские связи, браки и изменения фамилий.

Ответь компактным JSON следующей структуры:

{
  "people": [["#1:1", "дата рождения", "место рождения"]],
  "parents": [["#2:2", "#1:1"], ["#2:2", "#1:2"]],
  "marriages": [["#1:1", "#1:2", "дата брака"]],
  "surname_changes": [["#1:2", "новая фамилия"]]
}

Даты записывай в формате YYYY-MM-DD.
Неизвестные значения обозначай null.
Учитывай контекст, местоимения и падежи.
Не объединяй разных людей с одинаковыми именами.
Пример структуры. Ссылки вычисляй только по исходному тексту. Ссылка вместо ФИО: "#N:K", где N — номер предложения, K — номер группы слов с заглавной буквы (с 1, включая «Их» и места, пропуская «Другой»). Альтернатива "#N:ФИО" для точного имени в предложении. Повторяй одну ссылку во всех связях участника. Людей без атрибутов можно указать только в связях. Без ID.
При «их сын», «их дочь», списках детей и «его родители» проверь каждого ребёнка и обоих родителей. Учитывай отрицания. Даты брака и архива не даты рождения.
В parents сначала ребёнок, затем родитель. В marriages оба супруга и дата.
Перечисли всех названных участников, включая детей и супругов.
Если нельзя однозначно различить полных тёзок, не утверждай связь между ними.
Не выдумывай отсутствующие сведения.
Не добавляй пояснений вне JSON.

Исходный текст:

"""

WireID = Annotated[StrictInt, Field(gt=0, le=2**31 - 1)]
WireText = Annotated[str, StringConstraints(min_length=1, max_length=200)]
WireValue = WireID | WireText | None


class SemanticResponse(Model):
    schema_version: Literal["1"] = "1"
    people: list[Annotated[list[WireValue], Field(min_length=4, max_length=4)]] = Field(
        max_length=250
    )
    parents: list[Annotated[list[WireValue], Field(min_length=2, max_length=2)]] = Field(
        max_length=500
    )
    marriages: list[Annotated[list[WireValue], Field(min_length=3, max_length=3)]] = Field(
        max_length=250
    )
    surname_changes: list[Annotated[list[WireValue], Field(min_length=2, max_length=2)]] = Field(
        max_length=250
    )

    anchors: dict[str, list[StrictInt]] = Field(default_factory=dict, max_length=250)

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if not self.anchors:
            data.pop("anchors", None)
        return data

    @model_validator(mode="after")
    def check_references(self):
        def clean(value):
            return isinstance(value, str) and value == value.strip() and value.isprintable()

        def date(value):
            return value is None or (
                clean(value)
                and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
                and temporal_value(value) is not None
            )

        people = set()
        for identifier, name, born, place in self.people:
            if type(identifier) is not int or identifier <= 0:
                raise PydanticCustomError("semantic_person_id", "Invalid person ID")
            if identifier in people:
                raise PydanticCustomError("semantic_duplicate_id", "Duplicate person ID")
            if not date(born):
                raise PydanticCustomError("semantic_birth_date", "Invalid birth date")
            if not clean(name) or (place is not None and not clean(place)):
                raise PydanticCustomError("semantic_person_text", "Invalid person text")
            people.add(identifier)

        valid_keys = {str(code) for code in people}
        for key, span in self.anchors.items():
            if key not in valid_keys or len(span) != 2 or not 0 <= span[0] < span[1]:
                raise ValueError("Invalid source anchor")
        for field in ("parents", "marriages"):
            for index, (left, right, *values) in enumerate(getattr(self, field)):
                for position, identifier in enumerate((left, right)):
                    if type(identifier) is not int or identifier not in people:
                        raise ValidationError.from_exception_data(
                            type(self).__name__,
                            [
                                dict(
                                    type=PydanticCustomError(
                                        "semantic_relation_id", "Unknown relation ID"
                                    ),
                                    loc=(field, index, position),
                                    input=None,
                                )
                            ],
                        )
                if left == right:
                    raise PydanticCustomError("semantic_relation_self", "Relation refers to itself")
                if values and not date(values[0]):
                    raise PydanticCustomError("semantic_marriage_date", "Invalid marriage date")

        for index, (identifier, surname) in enumerate(self.surname_changes):
            if type(identifier) is not int or identifier not in people:
                raise ValidationError.from_exception_data(
                    type(self).__name__,
                    [
                        dict(
                            type=PydanticCustomError("semantic_relation_id", "Unknown relation ID"),
                            loc=("surname_changes", index, 0),
                            input=None,
                        )
                    ],
                )
            if not clean(surname):
                raise PydanticCustomError("semantic_surname", "Invalid surname change")
        return self


def salvage_relation_ids(payload):
    """Retain strictly valid rows, without inferring an identity from a name."""
    if not isinstance(payload, dict):
        return None
    fields = {"parents": (2, 500), "marriages": (3, 250), "surname_changes": (2, 250)}
    for field, (_, maximum) in fields.items():
        if not isinstance(payload.get(field), list) or len(payload[field]) > maximum:
            return None
    base = dict(payload, **{field: [] for field in fields})
    try:
        people = SemanticResponse.model_validate(base, strict=True).people
    except ValidationError:
        return None
    ids = {person[0] for person in people}
    decimal_ids = {str(identifier): identifier for identifier in ids}
    failures = []
    for field, (size, _) in fields.items():
        for index, row in enumerate(payload[field]):
            if not isinstance(row, list) or len(row) != size:
                # This recovery is specifically for relation references.
                return None
            row = row.copy()
            bad = False
            for position in range(1 if field == "surname_changes" else 2):
                identifier = row[position]
                if isinstance(identifier, str) and identifier in decimal_ids:
                    row[position] = decimal_ids[identifier]
                elif type(identifier) is not int or identifier not in ids:
                    failures.append(f"{field}.{index}.{position}")
                    bad = True
            if not bad:
                base[field].append(row)
    try:
        return SemanticResponse.model_validate(base, strict=True), failures
    except ValidationError:
        return None


def relation_error_guidance(violations):
    paths = [
        item["path"]
        for item in violations
        if item.get("code") == "semantic_relation_id"
        and re.fullmatch(
            r"(parents|marriages|surname_changes)\.[0-9]{1,3}\.[01]", item.get("path", "")
        )
    ]
    return (
        "\nИсправь semantic_relation_id в " + ", ".join(paths[:4]) + ". "
        "Укажи существующие целочисленные ID из people. Верни полный объект."
        if paths
        else ""
    )


class RelationRepairRow(Model):
    path: Annotated[str, Field(pattern=r"^(parents|marriages|surname_changes)\.[0-9]{1,3}$")]
    row: Annotated[list[WireValue], Field(min_length=2, max_length=3)]

    @property
    def field(self):
        return self.path.split(".")[0]

    @property
    def endpoints(self):
        return self.row[: 1 if self.field == "surname_changes" else 2]


class SemanticRelationRepair(Model):
    """Additive correction of explicitly rejected rows in a frozen ID namespace."""

    repairs: list[RelationRepairRow] = Field(max_length=1000)
    people: list[Annotated[list[WireValue], Field(min_length=4, max_length=4)]] = Field(
        default_factory=list, max_length=250
    )

    def apply(self, candidates, errors):
        expected = {path.rsplit(".", 1)[0] for path in errors}
        paths = {repair.path for repair in self.repairs}
        if len(paths) != len(self.repairs) or not paths <= expected:
            raise ValueError("Invalid repair slots")
        fields = ("parents", "marriages", "surname_changes")
        additions = {field: [] for field in fields}
        # Validate the namespace first. A duplicate person ID would make all
        # endpoint references ambiguous, including otherwise valid patches.
        people = SemanticResponse.model_validate(
            dict(candidates, people=candidates["people"] + self.people), strict=True
        ).people

        def relation_key(field, row):
            if field == "marriages":
                return (*sorted(row[:2]), row[2])
            return tuple(row)

        existing = {
            field: {relation_key(field, row) for row in candidates[field]} for field in fields
        }
        selected = []
        for repair in self.repairs:
            field = repair.field
            try:
                SemanticResponse.model_validate(
                    dict(
                        people=people,
                        **{key: [repair.row] if key == field else [] for key in fields},
                    ),
                    strict=True,
                )
            except ValidationError:
                continue
            key = relation_key(field, repair.row)
            if key in existing[field]:
                continue
            existing[field].add(key)
            additions[field].append(repair.row)
            selected.append(repair)
        if self.repairs and not selected:
            raise ValueError("No valid repair rows")
        used = {value for repair in selected for value in repair.endpoints}
        new_people = [row for row in self.people if row[0] in used]
        # Full strict validation also rejects changed/reused IDs and new rows
        # with missing endpoints. The existing people and facts are immutable.
        combined = SemanticResponse.model_validate(
            dict(
                candidates,
                people=candidates["people"] + new_people,
                **{field: candidates[field] + additions[field] for field in fields},
            ),
            strict=True,
        )
        paths = {repair.path for repair in selected}
        return (
            combined,
            combined.model_copy(update={"people": new_people, **additions}),
            [error for error in errors if error.rsplit(".", 1)[0] not in paths],
            selected,
        )


class SemanticReviewResponse(Model):
    """The Reviewer proposes one source-backed, local contract correction."""

    text: WireText | None
    start: int | None = Field(ge=0)


class ReviewItem(SemanticReviewResponse):
    index: StrictInt = Field(ge=0, lt=4)


class SemanticReviewBatch(Model):
    decisions: list[ReviewItem] = Field(min_length=1, max_length=4)
