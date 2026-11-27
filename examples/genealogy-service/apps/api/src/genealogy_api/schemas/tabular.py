from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Format = Literal["csv", "sqlite"]
RelationshipKind = Literal["parent", "adoptive_parent", "spouse", "sibling"]


class MappingFields(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PersonColumns(MappingFields):
    name: Identifier
    id: Identifier | None = None
    sex: Identifier | None = None
    birth_date: Identifier | None = None
    birth_place: Identifier | None = None
    death_date: Identifier | None = None
    death_place: Identifier | None = None
    residence: Identifier | None = None
    father_id: Identifier | None = None
    mother_id: Identifier | None = None
    spouse_id: Identifier | None = None


class RelationColumns(MappingFields):
    subject: Identifier
    target: Identifier
    kind: Identifier


class TableMapping(MappingFields):
    people_table: Identifier
    people: PersonColumns
    relationships_table: Identifier | None = None
    relationships: RelationColumns | None = None

    @model_validator(mode="after")
    def require_identifiers(self):
        if bool(self.relationships_table) != bool(self.relationships):
            raise ValueError("Для связей нужны таблица и сопоставление колонок")
        if self.people.id is None and (
            self.relationships
            or self.people.father_id
            or self.people.mother_id
            or self.people.spouse_id
        ):
            raise ValueError("Для импорта связей сопоставьте идентификатор человека")
        return self


class TablePreview(BaseModel):
    name: str
    columns: list[str]
    rows: list[list[str | None]]


class TabularPreview(BaseModel):
    format: Format
    delimiter: str | None = None
    tables: list[TablePreview]


class ImportedPersonPreview(BaseModel):
    source_id: str
    name: str
    facts: dict[str, str]


class ImportedRelationPreview(BaseModel):
    subject: str
    target: str
    kind: RelationshipKind


class TabularReview(BaseModel):
    sha256: str
    person_count: int
    relationship_count: int
    people: list[ImportedPersonPreview]
    relationships: list[ImportedRelationPreview]
    warnings: list[str]
