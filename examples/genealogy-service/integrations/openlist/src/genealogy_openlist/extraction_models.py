"""Structured external extraction with raw fields and immutable source provenance."""

from typing import Literal

from genealogy_matching.models import NameParts
from genealogy_search.models import Model
from pydantic import Field, model_validator

from .models import OpenListRecord


class WikiField(Model):
    name: str
    raw_value: str
    quote: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    predicate: str | None = None
    assertion_id: str | None = None
    issue: str | None = None


class WikiSection(Model):
    heading: str
    raw_content: str
    text: str | None
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class OpenListExtraction(Model):
    schema_version: Literal["b-04.4"] = "b-04.4"
    source_name: Literal["Открытый список"] = "Открытый список"
    record: OpenListRecord
    classification: Literal["person", "not_person", "unsupported", "ambiguous", "malformed"]
    fields: tuple[WikiField, ...] = ()
    sections: tuple[WikiSection, ...] = ()
    name_parts: NameParts = Field(default_factory=NameParts)
    template_start: int | None = None
    template_end: int | None = None
    issues: tuple[str, ...] = ()
    review_required: Literal[True] = True

    @model_validator(mode="after")
    def evidence(self):
        text = self.record.content
        ids = {a.id for a in self.record.assertions}
        for field in self.fields:
            if text[field.start : field.end] != field.quote:
                raise ValueError("Wiki field span differs from source")
            if field.assertion_id is not None and field.assertion_id not in ids:
                raise ValueError("Unresolved external assertion")
        for section in self.sections:
            if text[section.start : section.end] != section.raw_content:
                raise ValueError("Wiki section differs from source")
        if self.classification == "person" and self.template_start is None:
            raise ValueError("A person extraction requires an exact subject-template span")
        if (self.template_start is None) != (self.template_end is None):
            raise ValueError("Both template offsets are required")
        if self.template_start is not None and not (
            0 <= self.template_start < self.template_end <= len(text)
        ):
            raise ValueError("Invalid template span")
        if self.classification != "person" and self.record.assertions:
            raise ValueError("Unclassified pages cannot carry subject assertions")
        return self
