"""Local C interfaces, deliberately separate from shared JSON contracts."""

import hashlib
import re
from calendar import monthrange
from collections import deque
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_serializer, model_validator

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, Field(min_length=1)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _date_bound(
    value: str | None, upper: bool = False, calendar: str = "unknown"
) -> tuple[int, int, int] | None:
    """Order only unambiguous numeric dates, without interpreting a calendar."""
    if value is None or not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
        return None
    parts = list(map(int, value.split("-")))
    year = parts[0]
    month = parts[1] if len(parts) > 1 else (12 if upper else 1)
    if not 1 <= year <= 9999 or not 1 <= month <= 12:
        raise ValueError("Invalid numeric date")
    leap_february = month == 2 and (
        calendar == "unknown" or (calendar == "julian" and year % 4 == 0)
    )
    last_day = monthrange(2000 if leap_february else year, month)[1]
    day = parts[2] if len(parts) > 2 else (last_day if upper else 1)
    if not 1 <= day <= last_day:
        raise ValueError("Invalid numeric date")
    return year, month, day


class UncertainValue(Model):
    value: Text | None = None
    precision: Literal["exact", "approximate", "range", "unknown"] = "unknown"
    earliest: Text | None = None
    latest: Text | None = None
    original: str | None = None

    @model_validator(mode="after")
    def coherent(self):
        if self.precision == "unknown" and any(
            v is not None for v in (self.value, self.earliest, self.latest)
        ):
            raise ValueError("Unknown information must have null value and bounds")
        if self.precision in {"exact", "approximate"} and not self.value:
            raise ValueError("Known information requires a value")
        if self.precision == "range" and (not self.earliest or not self.latest):
            raise ValueError("Both range bounds are required")
        return self


class HistoricalDate(UncertainValue):
    calendar: Literal["unknown", "julian", "gregorian"] = "unknown"

    @model_validator(mode="after")
    def chronological(self):
        # Do not apply Gregorian leap-year rules to an unknown or Julian calendar.
        start = _date_bound(self.earliest, calendar=self.calendar)
        end = _date_bound(self.latest, upper=True, calendar=self.calendar)
        if start and end and start > end:
            raise ValueError("Reversed date interval")
        _date_bound(self.value, calendar=self.calendar)
        return self


class SourceRef(Model):
    source_id: Identifier
    document_id: Identifier
    page_id: Identifier | None
    quote: str


class TextVersion(Model):
    id: Identifier
    sha256: Digest
    text: str
    source_id: Identifier
    document_id: Identifier
    page_id: Identifier

    @model_validator(mode="after")
    def checksum(self):
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.sha256:
            raise ValueError("Input text checksum differs")
        return self


class NameParts(Model):
    surname: Text | None = None
    given_name: Text | None = None
    patronymic: Text | None = None


class NameVariant(Model):
    original: Text
    kind: Literal["spelling", "known_variant", "abbreviation", "tentative"]
    basis: Text
    source_refs: tuple[SourceRef, ...] = Field(min_length=1)


class Mention(Model):
    """A source occurrence. A linked person ID alone does not confirm identity."""

    id: Identifier
    person_id: Identifier | None = None
    name: UncertainValue
    original_text: str
    parts: NameParts = Field(default_factory=NameParts)
    alternative_names: tuple[NameVariant, ...] = ()
    source_refs: tuple[SourceRef, ...] = Field(min_length=1)
    input_version_ids: tuple[Identifier, ...] = Field(min_length=1)
    confidence: float = Field(default=0.5, ge=0, le=1)


class Fact(Model):
    """Open predicate vocabulary keeps unknown B-03 assertions without loss."""

    id: Identifier
    subject_id: Identifier
    subject_kind: Literal["mention"] = "mention"
    predicate: Text
    value: UncertainValue
    source_refs: tuple[SourceRef, ...] = Field(min_length=1)
    confidence: float = Field(default=0.5, ge=0, le=1)
    basis: Text
    status: Literal["proposed"] = "proposed"
    contradicts_ids: tuple[Identifier, ...] = ()
    depends_on_ids: tuple[Identifier, ...] = Field(min_length=1)
    revision: int = Field(default=1, ge=1)
    related_mention_id: Identifier | None = None
    calendar: Literal["unknown", "julian", "gregorian"] = "unknown"


class EvidenceSpan(Model):
    entity_id: Identifier
    input_version_id: Identifier
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class MentionFacts(Model):
    """A view of assertions, preserving alternatives rather than choosing a winner."""

    mention: Mention
    facts: tuple[Fact, ...] = ()

    @model_validator(mode="after")
    def subjects(self):
        if any(f.subject_id != self.mention.id for f in self.facts):
            raise ValueError("Fact belongs to another mention")
        if len({f.id for f in self.facts}) != len(self.facts):
            raise ValueError("Duplicate fact IDs")
        return self

    def assertions(self, predicate: str) -> tuple[Fact, ...]:
        return tuple(f for f in self.facts if f.predicate == predicate)

    def dates(self, predicate: str) -> tuple[HistoricalDate, ...]:
        return tuple(
            HistoricalDate(**f.value.model_dump(), calendar=f.calendar)
            for f in self.assertions(predicate)
        )

    @property
    def birth_dates(self) -> tuple[HistoricalDate, ...]:
        return self.dates("birth_date")

    @property
    def death_dates(self) -> tuple[HistoricalDate, ...]:
        return self.dates("death_date")

    @property
    def document_dates(self) -> tuple[HistoricalDate, ...]:
        return self.dates("document_date")

    @property
    def ages(self) -> tuple[Fact, ...]:
        return self.assertions("age")

    @property
    def relatives(self) -> tuple[Fact, ...]:
        return tuple(
            f
            for f in self.facts
            if f.predicate in {"parent", "father", "mother", "spouse", "relative"}
        )


class PersonHypothesis(Model):
    id: Identifier
    mention_ids: tuple[Identifier, ...] = Field(min_length=1)
    basis: Text
    status: Literal["proposed"] = "proposed"


class ResearcherConfirmation(Model):
    researcher_id: Identifier
    confirmed_at: datetime
    basis: Text

    @model_validator(mode="after")
    def aware(self):
        if self.confirmed_at.tzinfo is None or self.confirmed_at.utcoffset() is None:
            raise ValueError("Confirmation requires an explicit timezone")
        return self


class ConfirmedIdentity(Model):
    """Externally supplied research decision; a local ID is not authentication."""

    id: Identifier
    person_id: Identifier
    mention_ids: tuple[Identifier, ...] = Field(min_length=1)
    confirmation: ResearcherConfirmation
    status: Literal["researcher_confirmed"] = "researcher_confirmed"


class MatchingDataset(Model):
    schema_version: Literal["c-01.1"] = "c-01.1"
    inputs: tuple[TextVersion, ...]
    mentions: tuple[Mention, ...]
    facts: tuple[Fact, ...] = ()
    spans: tuple[EvidenceSpan, ...] = ()
    hypotheses: tuple[PersonHypothesis, ...] = ()
    identities: tuple[ConfirmedIdentity, ...] = ()
    extraction_version_id: Identifier | None = None
    artifact_sha256: Digest | None = None
    source_snapshot: dict | None = None
    input_status: Literal["available", "stale"] = "available"
    limitations: tuple[str, ...] = ()
    semantic_windows: dict[Identifier, tuple[dict[str, JsonValue], ...]] = Field(
        default_factory=dict
    )

    @model_serializer(mode="wrap")
    def omit_empty_semantic_windows(self, handler):
        data = handler(self)
        if not data.get("semantic_windows"):
            data.pop("semantic_windows", None)
        return data

    @model_validator(mode="after")
    def references(self):
        inputs = {v.id: v for v in self.inputs}
        if not self.semantic_windows.keys() <= inputs.keys():
            raise ValueError("Semantic evidence belongs to a missing input")
        mentions = {m.id: m for m in self.mentions}
        facts = {f.id: f for f in self.facts}
        all_ids = [
            v.id
            for v in (*self.inputs, *self.mentions, *self.facts, *self.hypotheses, *self.identities)
        ]
        if len(set(all_ids)) != len(all_ids):
            raise ValueError("Duplicate IDs")
        if self.extraction_version_id in all_ids:
            raise ValueError("Extraction version ID collides with an entity or input")
        if self.artifact_sha256 is not None and self.extraction_version_id is None:
            raise ValueError("Artifact checksum requires its extraction version ID")
        if self.source_snapshot is not None and not any(
            self.source_snapshot.get("id") == v.source_id
            and self.source_snapshot.get("original_text") == v.text
            for v in self.inputs
        ):
            raise ValueError("Source snapshot is not tied to an input text")
        for mention in self.mentions:
            if len(set(mention.input_version_ids)) != len(mention.input_version_ids):
                raise ValueError("Duplicate mention input versions")
            if not set(mention.input_version_ids) <= inputs.keys():
                raise ValueError("Unresolved mention input version")
            versions = [inputs[k] for k in mention.input_version_ids]
            self._check_sources(mention.source_refs, versions)
            if not any(mention.original_text in ref.quote for ref in mention.source_refs):
                raise ValueError("Original mention text is absent from its source quotes")
            if mention.name.original is not None and not any(
                mention.name.original in ref.quote for ref in mention.source_refs
            ):
                raise ValueError("Original name is absent from its source quotes")
            for variant in mention.alternative_names:
                self._check_sources(variant.source_refs, versions)
        allowed = {*mentions, *facts, *inputs}
        for fact in self.facts:
            if fact.subject_id not in mentions:
                raise ValueError("Unresolved fact subject")
            parent = mentions[fact.subject_id]
            if not set(fact.depends_on_ids) <= allowed:
                raise ValueError("Unresolved fact dependency")
            if fact.subject_id not in fact.depends_on_ids or not set(
                parent.input_version_ids
            ).intersection(fact.depends_on_ids):
                raise ValueError("Fact must depend on its mention and input text")
            if len(set(fact.depends_on_ids)) != len(fact.depends_on_ids):
                raise ValueError("Duplicate dependencies")
            if fact.related_mention_id is not None and fact.related_mention_id not in mentions:
                raise ValueError("Unresolved relative mention")
            if fact.id in fact.depends_on_ids or fact.id in fact.contradicts_ids:
                raise ValueError("Self-referential fact")
            for other_id in fact.contradicts_ids:
                other = facts.get(other_id)
                if other is None or (other.subject_id, other.predicate) != (
                    fact.subject_id,
                    fact.predicate,
                ):
                    raise ValueError("Invalid contradiction reference")
            if len(set(fact.contradicts_ids)) != len(fact.contradicts_ids):
                raise ValueError("Duplicate contradiction references")
            versions = [inputs[k] for k in fact.depends_on_ids if k in inputs]
            if not set(v.id for v in versions) <= set(parent.input_version_ids):
                raise ValueError("Fact input is not an input of its mention")
            self._check_sources(fact.source_refs, versions)
            if fact.predicate in {"birth_date", "death_date", "document_date"}:
                HistoricalDate(**fact.value.model_dump(), calendar=fact.calendar)
        entities = {**mentions, **facts}
        seen = set()
        for span in self.spans:
            pair = (span.entity_id, span.input_version_id)
            if (
                pair in seen
                or span.entity_id not in entities
                or span.input_version_id not in inputs
            ):
                raise ValueError("Duplicate or unresolved span")
            seen.add(pair)
            version = inputs[span.input_version_id]
            entity = entities[span.entity_id]
            deps = (
                entity.input_version_ids if isinstance(entity, Mention) else entity.depends_on_ids
            )
            if version.id not in deps or not (span.start < span.end <= len(version.text)):
                raise ValueError("Span outside entity input")
            matching_refs = [
                r
                for r in entity.source_refs
                if (r.source_id, r.document_id) == (version.source_id, version.document_id)
                and r.page_id in {None, version.page_id}
            ]
            if not matching_refs or not any(
                r.quote == version.text[span.start : span.end] for r in matching_refs
            ):
                raise ValueError("Span quote differs from source")
        # Reject dependency cycles, including cycles through another fact.
        incoming = {
            fid: sum(d in facts for d in fact.depends_on_ids) for fid, fact in facts.items()
        }
        dependents = {fid: [] for fid in facts}
        for fid, fact in facts.items():
            for dep in fact.depends_on_ids:
                if dep in facts:
                    dependents[dep].append(fid)
        ready = deque(fid for fid, count in incoming.items() if count == 0)
        visited = 0
        while ready:
            visited += 1
            for child in dependents[ready.popleft()]:
                incoming[child] -= 1
                if incoming[child] == 0:
                    ready.append(child)
        if visited != len(facts):
            raise ValueError("Cyclic fact dependencies")
        for group in (*self.hypotheses, *self.identities):
            if (
                len(set(group.mention_ids)) != len(group.mention_ids)
                or not set(group.mention_ids) <= mentions.keys()
            ):
                raise ValueError("Duplicate or unresolved identity mentions")
        assigned = {}
        for identity in self.identities:
            for mid in identity.mention_ids:
                if mid in assigned and assigned[mid] != identity.person_id:
                    raise ValueError("Conflicting confirmed identities")
                if mentions[mid].person_id not in {None, identity.person_id}:
                    raise ValueError("Identity conflicts with linked person ID")
                assigned[mid] = identity.person_id
        return self

    @staticmethod
    def _check_sources(refs, versions):
        for ref in refs:
            if not any(
                (ref.source_id, ref.document_id) == (v.source_id, v.document_id)
                and ref.page_id in {None, v.page_id}
                and ref.quote in v.text
                for v in versions
            ):
                raise ValueError("Source reference is not supported by an input text")

    def record(self, mention_id: str) -> MentionFacts:
        mention = next((m for m in self.mentions if m.id == mention_id), None)
        if mention is None:
            raise KeyError(mention_id)
        return MentionFacts(
            mention=mention, facts=tuple(f for f in self.facts if f.subject_id == mention_id)
        )
