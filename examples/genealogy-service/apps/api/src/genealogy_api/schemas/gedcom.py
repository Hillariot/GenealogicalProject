from typing import Literal

from pydantic import BaseModel


class PreviewEvent(BaseModel):
    kind: str
    date: str | None
    place: str | None


class PreviewPerson(BaseModel):
    source_id: str
    name: str | None
    events: list[PreviewEvent]


class PreviewRelationship(BaseModel):
    family_id: str
    subject: str
    target: str
    kind: Literal["spouse", "parent", "adoptive_parent"]
    date: str | None
    place: str | None


class GedcomPreview(BaseModel):
    sha256: str
    version: str
    people: list[PreviewPerson]
    relationships: list[PreviewRelationship]
    warnings: list[str]
