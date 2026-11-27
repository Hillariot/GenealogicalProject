"""Validate explicit field mappings and prepare an immutable tabular import."""

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256

from genealogy_api.document_text import CSV, checked_text
from genealogy_api.schemas.tabular import TableMapping
from genealogy_api.service_errors import ServiceError
from genealogy_api.tabular_source import CSV_TABLE, MAX_CELL, open_source

MAX_PEOPLE = 500
MAX_RELATIONS = 1500
FACTS = ("sex", "birth_date", "birth_place", "death_date", "death_place", "residence")
REFERENCES = {"father_id": "parent", "mother_id": "parent", "spouse_id": "spouse"}
KINDS = {"parent", "adoptive_parent", "spouse", "sibling"}


@dataclass(frozen=True)
class SourceRow:
    table: str
    number: int
    start: int
    end: int

    def location(self):
        return {"table": self.table, "row": self.number}


@dataclass(frozen=True)
class PersonRow:
    source_id: str
    name: str
    facts: dict[str, str]
    source: SourceRow


@dataclass(frozen=True)
class RelationRow:
    subject: str
    target: str
    kind: str
    source: SourceRow


@dataclass(frozen=True)
class TabularPlan:
    text: str
    digest: str
    review_sha256: str
    format: str
    mapping: TableMapping
    people: list[PersonRow]
    relations: list[RelationRow]
    warnings: list[str]

    def review(self):
        return {
            "sha256": self.review_sha256,
            "person_count": len(self.people),
            "relationship_count": len(self.relations),
            "people": [
                {"source_id": person.source_id, "name": person.name, "facts": person.facts}
                for person in self.people[:10]
            ],
            "relationships": [
                {"subject": edge.subject, "target": edge.target, "kind": edge.kind}
                for edge in self.relations[:10]
            ],
            "warnings": self.warnings,
        }


def _value(value, row):
    if value is None or value == "":
        return None
    if isinstance(value, bytes) or (isinstance(value, float) and not math.isfinite(value)):
        raise ServiceError(422, f"Недопустимое значение в записи {row}")
    text = str(value)
    if len(text) > MAX_CELL:
        raise ServiceError(413, f"Значение в записи {row} превышает {MAX_CELL} символов")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise ServiceError(422, f"Недопустимые символы в записи {row}")
    return text.strip() or None


def _mapped_rows(source, table, columns, limit):
    if table not in source.tables or not set(columns.values()) <= set(source.tables[table]):
        raise ServiceError(422, "В выбранной таблице нет указанных столбцов")
    for index, row in enumerate(source.rows(table, list(columns.values()), limit + 1)):
        if index == limit:
            raise ServiceError(413, f"Таблица {table} содержит больше {limit} записей")
        number, cells = row
        yield (
            number,
            {field: _value(value, number) for field, value in zip(columns, cells, strict=True)},
        )


def prepare_import(content: bytes, mime: str, mapping: TableMapping) -> TabularPlan:
    if mime == CSV and (mapping.people_table != CSV_TABLE or mapping.relationships_table):
        raise ServiceError(422, "Для CSV укажите ссылки на родственников в строках людей")
    chunks = []
    offset = 0

    def citation(table, number, fields, values):
        nonlocal offset
        lines = [f"{table}, запись {number}"]
        lines.extend(
            f"{column}: {values[key]}" for key, column in fields.items() if values[key] is not None
        )
        chunk = "\n".join(lines)
        source = SourceRow(table, number, offset, offset + len(chunk))
        chunks.append(chunk)
        offset = source.end + 2
        return source

    people = []
    pending = []
    ids = set()
    with open_source(content, mime) as source:
        fields = mapping.people.model_dump(exclude_none=True)
        for number, values in _mapped_rows(source, mapping.people_table, fields, MAX_PEOPLE):
            if not any(values.values()):
                continue
            name = values["name"]
            if not name:
                raise ServiceError(422, f"В записи {number} отсутствует имя")
            source_id = values.get("id") if "id" in fields else str(number)
            if not source_id or source_id in ids:
                raise ServiceError(
                    422, f"В записи {number} отсутствует или повторяется идентификатор человека"
                )
            ids.add(source_id)
            row = citation(mapping.people_table, number, fields, values)
            facts = {key: values[key] for key in FACTS if values.get(key) is not None}
            people.append(PersonRow(source_id, name, facts, row))
            for field, kind in REFERENCES.items():
                if target := values.get(field):
                    pending.append(RelationRow(target, source_id, kind, row))
        if mapping.relationships_table and mapping.relationships:
            fields = mapping.relationships.model_dump()
            for number, values in _mapped_rows(
                source, mapping.relationships_table, fields, MAX_RELATIONS
            ):
                if not any(values.values()):
                    continue
                subject, target, kind = values["subject"], values["target"], values["kind"]
                if not subject or not target or not kind or kind.lower() not in KINDS:
                    raise ServiceError(
                        422, f"В записи связей {number} нужны участники и допустимый тип связи"
                    )
                row = citation(mapping.relationships_table, number, fields, values)
                pending.append(RelationRow(subject, target, kind.lower(), row))
    if not people:
        raise ServiceError(422, "После сопоставления в файле не осталось записей о людях")
    if len(pending) > MAX_RELATIONS:
        raise ServiceError(413, f"Поддерживается до {MAX_RELATIONS} связей в одном импорте")

    relations = []
    seen = set()
    for edge in pending:
        if edge.subject == edge.target or not {edge.subject, edge.target} <= ids:
            raise ServiceError(
                422, f"В записи {edge.source.number} неверная ссылка на родственника"
            )
        endpoints = (edge.subject, edge.target)
        if edge.kind in {"spouse", "sibling"}:
            endpoints = tuple(sorted(endpoints))
        key = (edge.kind, *endpoints)
        if key not in seen:
            seen.add(key)
            relations.append(edge)
    warnings = []
    groups = Counter(" ".join(person.name.split()).casefold() for person in people)
    matching_names = sum(count > 1 for count in groups.values())
    if matching_names:
        warnings.append(f"Совпадающих имён: {matching_names}. Записи будут сохранены отдельно.")
    if repeated := len(pending) - len(relations):
        warnings.append(f"Повторяющихся связей: {repeated}. Каждая связь будет сохранена один раз.")
    text = checked_text("\n\n".join(chunks))
    digest = sha256(content).hexdigest()
    mapping_bytes = json.dumps(mapping.model_dump(), sort_keys=True, ensure_ascii=False).encode()
    review_sha256 = sha256(
        b"tabular-1\0" + bytes.fromhex(digest) + mapping_bytes + b"\0" + text.encode()
    ).hexdigest()
    return TabularPlan(
        text,
        digest,
        review_sha256,
        "csv" if mime == CSV else "sqlite",
        mapping,
        people,
        relations,
        warnings,
    )
