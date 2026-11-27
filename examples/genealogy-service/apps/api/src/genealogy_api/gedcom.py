"""Parse basic GEDCOM lineage records without resolving external references."""

import codecs
import re
from dataclasses import dataclass, field
from hashlib import sha256

from genealogy_api.document_text import checked_text
from genealogy_api.service_errors import ServiceError

_POINTER = r"@[^@\s]{1,128}@"
_LINE = re.compile(rf"([0-9]{{1,2}}) +(?:({_POINTER}) +)?([A-Za-z0-9_]+)(?: (.*))?")
_VERSIONS = re.compile(r"(?:5\.5(?:\.1)?|7\.0(?:\.[0-9]+)?)")
_EVENTS = {
    "BIRT": "birth",
    "DEAT": "death",
    "BAPM": "baptism",
    "BURI": "burial",
    "RESI": "residence",
}


@dataclass
class Line:
    tag: str
    value: str
    start: int
    end: int
    xref: str | None = None
    children: list["Line"] = field(default_factory=list)

    def all(self, tag: str):
        return [node for node in self.children if node.tag == tag]

    def first(self, tag: str):
        return next((node for node in self.children if node.tag == tag), None)


@dataclass(frozen=True)
class Link:
    family_id: str
    subject: str
    target: str
    kind: str
    evidence: tuple[Line, ...]
    qualifier: str = ""
    date: str | None = None
    place: str | None = None
    former: bool = False


@dataclass(frozen=True)
class Gedcom:
    text: str
    digest: str
    version: str
    people: dict[str, Line]
    links: list[Link]
    warnings: list[str]

    def preview(self) -> dict:
        return {
            "sha256": self.digest,
            "version": self.version,
            "people": [
                {
                    "source_id": xref,
                    "name": person_name(person),
                    "events": [
                        {
                            "kind": name,
                            "date": value(event.first("DATE")),
                            "place": value(event.first("PLAC")),
                        }
                        for event in person.children
                        if (name := _EVENTS.get(event.tag))
                    ],
                }
                for xref, person in self.people.items()
            ],
            "relationships": [
                {
                    "family_id": link.family_id,
                    "subject": link.subject,
                    "target": link.target,
                    "kind": link.kind,
                    "date": link.date,
                    "place": link.place,
                }
                for link in self.links
            ],
            "warnings": self.warnings,
        }


def value(node: Line | None) -> str | None:
    if node is None:
        return None
    parts = [node.value]
    for child in node.children:
        if child.tag == "CONC":
            parts.append(child.value)
        elif child.tag == "CONT":
            parts.extend(("\n", child.value))
    return "".join(parts).strip() or None


def person_name(person: Line) -> str | None:
    raw = value(person.first("NAME"))
    return " ".join(raw.replace("/", " ").split()) if raw and raw.replace("/", "").strip() else None


def _decode(content: bytes) -> tuple[str, str | None]:
    header = content.splitlines()[:128]
    encoding = next(
        (
            pieces[2].upper()
            for line in header
            if len(pieces := line.split(maxsplit=2)) == 3 and pieces[:2] == [b"1", b"CHAR"]
        ),
        None,
    )
    codec = {
        None: "utf-8-sig",
        b"UTF-8": "utf-8-sig",
        b"ASCII": "ascii",
        b"ANSEL": "ascii",
        b"ANSI": "cp1252",
        b"CP1251": "cp1251",
        b"WINDOWS-1251": "cp1251",
        b"CP1252": "cp1252",
        b"WINDOWS-1252": "cp1252",
    }.get(encoding)
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        codec = "utf-16"
    elif content.startswith(codecs.BOM_UTF8):
        codec = "utf-8-sig"
    if encoding == b"ANSI" and codec == "cp1252":
        # Legacy exporters use ANSI for the platform code page without naming it.
        cyrillic = content.decode("cp1251", errors="replace")
        if re.search(r"[А-Яа-яЁё]{3,}", cyrillic):
            codec = "cp1251"
    if codec is None:
        raise ServiceError(422, "Кодировка GEDCOM не поддерживается. Экспортируйте файл в UTF-8")
    try:
        return checked_text(content.decode(codec)), codec
    except UnicodeDecodeError as exc:
        raise ServiceError(422, "Ошибка кодировки GEDCOM. Экспортируйте файл в UTF-8") from exc


def parse_gedcom(content: bytes) -> Gedcom:
    text, codec = _decode(content)
    records = []
    stack: list[Line] = []
    offset = 0
    for number, raw in enumerate(text.splitlines(keepends=True), 1):
        if number > 30_000 or len(raw) > 8194:
            raise ServiceError(413, "Превышен лимит длины строки или числа строк GEDCOM")
        line = raw.rstrip("\r\n")
        start, offset = offset, offset + len(raw)
        if not line.strip():
            continue
        match = _LINE.fullmatch(line)
        if not match or len(line) > 8192:
            raise ServiceError(422, f"Недопустимая строка GEDCOM {number}")
        level, xref, tag, payload = match.groups()
        depth = int(level)
        if depth > len(stack) or (depth and xref):
            raise ServiceError(422, f"Неверный уровень вложенности GEDCOM в строке {number}")
        node = Line(tag.upper(), payload or "", start, start + len(line), xref)
        del stack[depth:]
        if depth:
            stack[-1].children.append(node)
        else:
            records.append(node)
        stack.append(node)
    if (
        len(records) < 2
        or records[0].tag != "HEAD"
        or records[-1].tag != "TRLR"
        or any(node.tag in {"HEAD", "TRLR"} for node in records[1:-1])
        or any(node.xref or node.value for node in (records[0], records[-1]))
        or records[-1].children
    ):
        raise ServiceError(422, "Обязательные записи HEAD и TRLR отсутствуют или повреждены")
    header = records[0].first("GEDC")
    version = value(header.first("VERS") if header else None)
    if not version or not _VERSIONS.fullmatch(version):
        raise ServiceError(422, "Поддерживаются GEDCOM 5.5, 5.5.1 и 7.0")
    if version.startswith("7.") and codec != "utf-8-sig":
        raise ServiceError(422, "Для GEDCOM 7 требуется UTF-8")

    ids = set()
    people = {}
    families = {}
    for record in records[1:-1]:
        if record.xref:
            if record.xref in ids or record.xref == "@VOID@":
                raise ServiceError(422, "Недопустимый или повторный идентификатор GEDCOM")
            ids.add(record.xref)
        if record.tag in {"INDI", "FAM"}:
            if not record.xref:
                raise ServiceError(422, "У записи INDI или FAM отсутствует идентификатор")
            (people if record.tag == "INDI" else families)[record.xref] = record
    if not people:
        raise ServiceError(422, "В GEDCOM нет записей о людях")
    if len(people) > 500 or len(families) > 500:
        raise ServiceError(413, "За один раз можно импортировать до 500 человек и 500 семей")

    children: dict[str, dict[str, Line]] = {xref: {} for xref in families}
    partners: dict[str, dict[str, Line]] = {xref: {} for xref in families}
    pedigree: dict[tuple[str, str], str] = {}
    missing = set()
    for xref, person in people.items():
        for tag, bucket in (("FAMC", children), ("FAMS", partners)):
            for ref in person.all(tag):
                target = value(ref)
                if target in families:
                    bucket[target][xref] = ref
                    if tag == "FAMC":
                        pedigree[(target, xref)] = (value(ref.first("PEDI")) or "").lower()
                elif target != "@VOID@":
                    missing.add(target or "—")

    for family_id, family in families.items():
        for tag, bucket in (("HUSB", partners), ("WIFE", partners), ("CHIL", children)):
            for ref in family.all(tag):
                target = value(ref)
                if target in people:
                    bucket[family_id][target] = ref
                elif target != "@VOID@":
                    missing.add(target or "—")
    if missing:
        raise ServiceError(
            422, "GEDCOM содержит ссылки на отсутствующие записи: " + ", ".join(sorted(missing)[:5])
        )

    links = []
    warnings = []
    for family_id, family in families.items():
        adults, minors = partners[family_id], children[family_id]
        if len(adults) > 2 or adults.keys() & minors.keys():
            raise ServiceError(422, f"Противоречивый состав семьи {family_id}")
        if len(adults) == 2:
            first, second = sorted(adults)
            marriage = family.first("MARR")
            links.append(
                Link(
                    family_id,
                    first,
                    second,
                    "spouse",
                    (adults[first], adults[second]),
                    date=value(marriage.first("DATE")) if marriage else None,
                    place=value(marriage.first("PLAC")) if marriage else None,
                    former=family.first("DIV") is not None,
                )
            )
        for child, child_ref in minors.items():
            kind = pedigree.get((family_id, child), "")
            if kind not in {"", "birth", "adopted"}:
                warnings.append(
                    f"Семья {family_id}, запись {child}: тип родительства {kind} пропущен."
                )
                continue
            relationship = "adoptive_parent" if kind == "adopted" else "parent"
            for adult, adult_ref in adults.items():
                links.append(
                    Link(family_id, adult, child, relationship, (adult_ref, child_ref), kind)
                )
    if len(links) > 1500:
        raise ServiceError(413, "За один раз можно импортировать до 1500 семейных связей")
    return Gedcom(text, sha256(content).hexdigest(), version, people, links, warnings)
