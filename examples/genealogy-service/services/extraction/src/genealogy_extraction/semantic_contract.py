"""Semantic v1 wire contract and the prompt used in the numeric-ID experiment."""

import re
from typing import Annotated, Literal

from pydantic import Field, StrictInt, StringConstraints, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from genealogy_extraction.core import Model
from genealogy_extraction.evidence_values import temporal_value

PROMPT = """
Проанализируй семейную хронику.

Извлеки всех людей, даты и места рождения,
родительские связи, браки и изменения фамилий.

Ответь компактным JSON следующей структуры:

{
  "people": [[1, "ФИО", "дата рождения", "место рождения"]],
  "parents": [[1, 2]],
  "marriages": [[1, 2, "дата брака"]],
  "surname_changes": [[1, "новая фамилия"]]
}

Даты записывай в формате YYYY-MM-DD.
Неизвестные значения обозначай null.
Учитывай контекст, местоимения и падежи.
Не объединяй разных людей с одинаковыми именами.
Первое поле people — уникальный положительный целочисленный ID человека.
В parents: ID ребёнка, ID родителя; в marriages: два ID супругов и дата;
в surname_changes: ID человека и новая фамилия.
Ссылайся только на ID из people. Различай полных тёзок разными ID.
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

        for identifier, surname in self.surname_changes:
            if type(identifier) is not int or identifier not in people or not clean(surname):
                raise PydanticCustomError("semantic_surname", "Invalid surname change")
        return self


class SemanticReviewResponse(Model):
    """The Reviewer proposes one source-backed, local contract correction."""

    text: WireText | None
    start: int | None = Field(ge=0)


class ReviewItem(SemanticReviewResponse):
    index: StrictInt = Field(ge=0, lt=4)


class SemanticReviewBatch(Model):
    decisions: list[ReviewItem] = Field(min_length=1, max_length=4)
