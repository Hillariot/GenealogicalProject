"""Resolve source addresses and legacy names before allocating local IDs."""

import re
from collections import Counter
from typing import Literal

from pydantic import Field, JsonValue, ValidationError, model_validator

from genealogy_extraction.core import Model, SemanticIdentityIssue
from genealogy_extraction.evidence_values import name_key
from genealogy_extraction.semantic_context import context_index, locate
from genealogy_extraction.semantic_contract import SemanticResponse
from genealogy_extraction.semantic_grounding import same_name_form, source_name_inventory

FIELDS = {"parents": 2, "marriages": 3, "surname_changes": 2}
LIMITS = {"parents": 500, "marriages": 250, "surname_changes": 250}


class SemanticRows(Model):
    """Keep row validation independent so one damaged reference cannot erase a window."""

    people: list[JsonValue] = Field(max_length=250)
    parents: list[JsonValue] = Field(max_length=500)
    marriages: list[JsonValue] = Field(max_length=250)
    surname_changes: list[JsonValue] = Field(max_length=250)
    schema_version: Literal["1", "2"] = "2"


class SemanticWireResponse(SemanticRows):
    @model_validator(mode="after")
    def legacy_diagnostics(self):
        # Older servers may still reply in the numeric format. Preserve the
        # existing error locations and partial-row recovery for those replies.
        if self.legacy:
            SemanticResponse.model_validate(
                self.model_dump(exclude={"schema_version"}), strict=True
            )
        return self

    @property
    def legacy(self):
        return (
            self.schema_version == "1"
            or bool(self.people)
            and all(
                isinstance(row, list) and len(row) == 4 and type(row[0]) is int
                for row in self.people
            )
            or not self.people
            and any(
                isinstance(row, list) and row and type(row[0]) is int
                for field in FIELDS
                for row in getattr(self, field)
            )
        )


class SemanticRecoveryResponse(Model):
    """Full named re-extraction, also accepting the old patch envelope on replay."""

    people: list[JsonValue] = Field(default_factory=list, max_length=250)
    parents: list[JsonValue] = Field(default_factory=list, max_length=500)
    marriages: list[JsonValue] = Field(default_factory=list, max_length=250)
    surname_changes: list[JsonValue] = Field(default_factory=list, max_length=250)
    repairs: list[JsonValue] | None = Field(default=None, max_length=1000)
    schema_version: Literal["1", "2"] = "2"

    @model_validator(mode="before")
    @classmethod
    def full_extraction_or_legacy_patch(cls, value):
        if (
            isinstance(value, dict)
            and "repairs" not in value
            and not {"people", *FIELDS} <= value.keys()
        ):
            raise ValueError("Incomplete extraction envelope")
        return value


def relation_key(field, row):
    return (*sorted(row[:2]), row[2]) if field == "marriages" else tuple(row)


def normalize(payload, source, base=None, *, owned_start=0):
    """Return canonical data and safe issue locations, using source-backed names.

    Legacy numeric tags are scoped to that single response. They never assign
    IDs in a new checkpoint. A duplicate tag or name is ambiguous.
    """
    empty = dict(people=[], parents=[], marriages=[], surname_changes=[])
    result = SemanticResponse.model_validate(base or empty).model_dump(mode="json")
    people_by_id = {row[0]: row for row in result["people"]}
    issues = []
    legacy_errors = []
    rows = payload.get("people", [])
    legacy = bool(rows) and all(
        isinstance(row, list) and len(row) == 4 and type(row[0]) is int for row in rows
    )
    tags = {}
    tag_counts = Counter(
        row[0] for row in rows if isinstance(row, list) and row and type(row[0]) is int
    )
    names = source_name_inventory(source, 0, len(source))
    index = (
        context_index(source)
        if any(
            isinstance(row, list) and any(isinstance(v, str) and v.startswith("#") for v in row)
            for field in ("people", *FIELDS)
            for row in payload.get(field, [])
        )
        else {}
    )
    anchors = result.setdefault("anchors", {})
    by_span = {tuple(span): int(key) for key, span in anchors.items()}
    next_id = max((row[0] for row in result["people"]), default=0) + 1
    listed = Counter()
    blocked = set()
    blocked_ids = set()
    matched_base = set()

    def issue(code, path):
        item = SemanticIdentityIssue(code=code, path=path)
        if item not in issues:
            issues.append(item)

    def matching(name):
        parts = name_key(name).split()
        return [row for row in result["people"] if same_name_form(parts, name_key(row[1]).split())]

    def legacy_matches(name, span, path):
        """Attach evidence to a frozen legacy row only for a unique source occurrence."""
        prior = [row for row in matching(name) if str(row[0]) not in anchors]
        if not prior:
            return []
        parts = name_key(name).split()
        spans = [
            bounds
            for runs in index.values()
            for bounds in runs
            if same_name_form(name_key(source[slice(*bounds)]).split(), parts)
        ]
        if len(prior) != 1 or spans != [span]:
            issue("ambiguous_participant", path)
            return None
        return prior

    def add(name, born=None, place=None):
        nonlocal next_id
        row = [next_id, name, born, place]
        SemanticResponse.model_validate(dict(empty, people=[row]), strict=True)
        if len(result["people"]) >= 250:
            raise ValueError("Participant limit")
        result["people"].append(row)
        people_by_id[next_id] = row
        next_id += 1
        return row[0]

    for i, row in enumerate(rows):
        path = f"people.{i}"
        if not isinstance(row, list) or len(row) not in (3, 4):
            issue("schema_violation", path)
            continue
        tag, name, born, place = row if len(row) == 4 else [None, *row]
        if len(row) == 4 and (type(tag) is not int or tag <= 0):
            issue("invalid_reference", path)
            continue
        span = None
        if isinstance(name, str) and name.startswith("#"):
            target = locate(source, index, name)
            if not target:
                issue("invalid_reference", path)
                continue
            name, span = target
        try:
            SemanticResponse.model_validate(
                dict(empty, people=[[1, name, born, place]]), strict=True
            )
        except ValidationError:
            # A named participant can survive damaged optional attributes.
            if len(row) == 4:
                issue("schema_violation", path)
                continue
            try:
                SemanticResponse.model_validate(
                    dict(empty, people=[[1, name, None, None]]), strict=True
                )
            except ValidationError:
                issue("schema_violation", path)
                continue
            try:
                SemanticResponse.model_validate(
                    dict(empty, people=[[1, name, born, None]]), strict=True
                )
            except ValidationError:
                born = None
                issue("schema_violation", f"{path}.1")
            try:
                SemanticResponse.model_validate(
                    dict(empty, people=[[1, name, None, place]]), strict=True
                )
            except ValidationError:
                place = None
                issue("schema_violation", f"{path}.2")
        key = name_key(name)
        listed[key] += 1
        found = matching(name) if base else []
        if span:
            found = [people_by_id[by_span[tuple(span)]]] if tuple(span) in by_span else []
        if span and not found and base:
            found = legacy_matches(name, span, path)
            if found is None:
                continue
        if len(found) > 1 or (found and found[0][0] in matched_base):
            issue("ambiguous_participant", path)
            blocked.add(key)
            blocked_ids.update(row[0] for row in found)
            continue
        if found:
            saved = found[0]
            if any(
                old is not None and new is not None and old != new
                for old, new in zip(saved[2:], (born, place), strict=True)
            ):
                issue("prior_conflict", path)
                blocked.add(key)
                blocked_ids.add(saved[0])
                continue
            identifier = saved[0]
            matched_base.add(identifier)
            if saved[2] is None:
                saved[2] = born
            if saved[3] is None:
                saved[3] = place
        else:
            try:
                identifier = add(name, born, place)
            except ValueError:
                issue("schema_violation", path)
                continue
        if span:
            anchors[str(identifier)] = span
            by_span[tuple(span)] = identifier
        if type(tag) is int and tag_counts[tag] == 1:
            tags[str(tag)] = identifier
        elif tag is not None:
            issue("invalid_reference", path)

    # A legacy repair can refer to the frozen checkpoint IDs. New extraction
    # rows do not share that namespace.
    repairs = payload.get("repairs")
    if repairs is not None and base:
        prior_tags = {str(row[0]): row[0] for row in base["people"]}
        collisions = {
            tag for tag in tags.keys() & prior_tags.keys() if tags[tag] != prior_tags[tag]
        } | {str(tag) for tag, count in tag_counts.items() if count > 1}
        tags = {
            tag: identifier
            for tag, identifier in (prior_tags | tags).items()
            if tag not in collisions
        }
        legacy = True
        for repair in repairs:
            if not isinstance(repair, dict):
                issue("schema_violation", "$")
                continue
            path = repair.get("path", "")
            if isinstance(path, str) and re.fullmatch(
                r"(parents|marriages|surname_changes)\.[0-9]{1,3}", path
            ):
                payload.setdefault(path.split(".")[0], []).append(repair.get("row"))
            else:
                issue("schema_violation", "$")

    def resolve(value, path):
        if legacy and (type(value) is int or isinstance(value, str) and value.isdecimal()):
            identifier = tags.get(str(value))
            if identifier is None or identifier in blocked_ids:
                legacy_errors.append(path)
                return None
            return identifier
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            issue("invalid_reference", path)
            return None
        if value.startswith("#"):
            target = locate(source, index, value)
            if not target:
                issue("invalid_reference", path)
                return None
            name, span = target
            if base and tuple(span) not in by_span:
                prior = legacy_matches(name, span, path)
                if prior is None:
                    return None
                if prior:
                    code = prior[0][0]
                    anchors[str(code)] = span
                    by_span[tuple(span)] = code
            if tuple(span) in by_span:
                return by_span[tuple(span)]
            try:
                code = add(name)
            except ValueError:
                issue("schema_violation", path)
                return None
            anchors[str(code)] = span
            by_span[tuple(span)] = code
            return code
        found = matching(value)
        if listed[name_key(value)] > 1 or name_key(value) in blocked:
            issue("ambiguous_participant", path)
            return None
        if len(found) == 1:
            if found[0][0] in blocked_ids:
                issue("ambiguous_participant", path)
                return None
            return found[0][0]
        if len(found) > 1:
            issue("ambiguous_participant", path)
            return None
        parts = name_key(value).split()
        occurrences = [name for name in names if same_name_form(name, parts)]
        if len(parts) >= 2 and len(occurrences) == 1:
            try:
                return add(value)
            except ValueError:
                issue("schema_violation", path)
                return None
        issue("ambiguous_participant" if len(occurrences) > 1 else "unknown_participant", path)
        return None

    for field, size in FIELDS.items():
        existing = {relation_key(field, row) for row in result[field]}
        proposed = payload.get(field, [])
        if len(proposed) > LIMITS[field]:
            issue("schema_violation", field)
        for i, row in enumerate(proposed[: LIMITS[field]]):
            path = f"{field}.{i}"
            if not isinstance(row, list) or len(row) != size:
                issue("schema_violation", path)
                continue
            count = 1 if field == "surname_changes" else 2
            endpoints = [resolve(value, f"{path}.{j}") for j, value in enumerate(row[:count])]
            if None in endpoints:
                continue
            candidate = endpoints + row[count:]
            people = [people_by_id[code] for code in dict.fromkeys(endpoints)]
            try:
                SemanticResponse.model_validate(
                    dict(empty, people=people, **{field: [candidate]}), strict=True
                )
            except ValidationError:
                if field != "marriages" or legacy:
                    issue("schema_violation", path)
                    continue
                candidate[2] = None
                try:
                    SemanticResponse.model_validate(
                        dict(empty, people=people, marriages=[candidate]), strict=True
                    )
                except ValidationError:
                    issue("schema_violation", path)
                    continue
                issue("schema_violation", f"{path}.2")
            key = relation_key(field, candidate)
            if key not in existing:
                if len(result[field]) >= LIMITS[field]:
                    issue("schema_violation", field)
                    continue
                result[field].append(candidate)
                existing.add(key)
    owned_names = source_name_inventory(source, owned_start, len(source))
    # The source inventory deliberately includes shorter competing forms
    # (e.g. patronymic + surname). Do not count those as additional people.
    full_names = {
        name
        for name in owned_names
        if not any(len(other) > len(name) and other[-len(name) :] == name for other in owned_names)
    }
    if (
        not legacy
        and len(result["people"]) < 2
        and any(
            not any(
                same_name_form(name, name_key(row[1]).split()[-len(name) :])
                for row in result["people"]
            )
            for name in full_names
        )
    ):
        issue("incomplete_participants", "people")
    return SemanticResponse.model_validate(result, strict=True), legacy_errors, issues


def recover_payload(payload, source, base=None, *, owned_start=0):
    """Validate the bounded envelope, then salvage independent rows."""
    if not isinstance(payload, dict):
        return None
    try:
        wire = SemanticRows.model_validate(payload, strict=True)
    except ValidationError:
        return None
    return normalize(wire.model_dump(), source, base, owned_start=owned_start)


def has_rows(payload):
    try:
        wire = SemanticRows.model_validate(payload, strict=True)
    except ValidationError:
        return False
    return bool(wire.people)
