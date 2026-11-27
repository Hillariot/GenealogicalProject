"""Read bounded, data-only document uploads."""

import codecs
import re
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from genealogy_api.service_errors import ServiceError

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TXT = "text/plain"
GEDCOM = "application/x-gedcom"
CSV = "text/csv"
SQLITE = "application/vnd.sqlite3"
TABULAR_MIMES = frozenset({CSV, SQLITE})
OPENLIST = "text/vnd.istoki.openlist"
IMPORT_MIMES = TABULAR_MIMES | {GEDCOM, OPENLIST}
SOURCE_EXTENSIONS = {
    ".docx": DOCX,
    ".txt": TXT,
    ".ged": GEDCOM,
    ".gedcom": GEDCOM,
    ".csv": CSV,
    ".sqlite": SQLITE,
    ".sqlite3": SQLITE,
    ".db": SQLITE,
}
MAX_TEXT_BYTES = 8 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_CYRILLIC = re.compile(r"[А-Яа-яЁё]+")
_BIGRAMS = set(
    "ст но то на ен ов ни ра во ко ро по го пр ре ос ал ли ер из ан ет ес "
    "ол ва от ив не де ил ел ия ри ый ка ле те ие ск ве ти до ма ор ла ря зд "
    "ну ит ек тр од ад ви бы мы ты си че ий се сн им ру ус ат чн".split()
)


def read_bounded(stream: BinaryIO, limit: int = MAX_TEXT_BYTES) -> bytes:
    content = stream.read(limit + 1)
    if len(content) > limit:
        raise ServiceError(413, "Текстовый файл превышает допустимый размер")
    if not content:
        raise ServiceError(415, "Файл пустой")
    return content


def checked_text(text: str) -> str:
    if len(text) > MAX_TEXT_CHARS:
        raise ServiceError(413, "Текст превышает лимит в 2 000 000 символов")
    if not text.strip() or _CONTROL.search(text):
        raise ServiceError(422, "В файле нет текста или найдены недопустимые символы")
    return text


def _russian_score(text: str) -> int:
    score = 0
    for word in _CYRILLIC.findall(text):
        lower = word.lower()
        score += 2 * len(word)
        score += 3 * sum(a + b in _BIGRAMS for a, b in zip(lower, lower[1:], strict=False))
        score -= 4 * sum(a.islower() and b.isupper() for a, b in zip(word, word[1:], strict=False))
    others = _CYRILLIC.sub("", text)
    score -= 6 * sum(ord(char) >= 128 for char in others if char.isalpha())
    score -= 8 * sum("\u2500" <= char <= "\u259f" for char in others)
    return score


def decode_txt(content: bytes) -> str:
    if content.startswith(
        (b"PK\x03\x04", b"%PDF-", b"\xd0\xcf\x11\xe0", b"\x89PNG", b"\xff\xd8\xff")
    ):
        raise ServiceError(415, "Содержимое файла не соответствует формату TXT")
    for signature, encoding in (
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
        (codecs.BOM_UTF8, "utf-8-sig"),
    ):
        if content.startswith(signature):
            try:
                return checked_text(content.decode(encoding))
            except UnicodeDecodeError as exc:
                raise ServiceError(422, "Текст повреждён в указанной кодировке") from exc
    try:
        return checked_text(content.decode("utf-8"))
    except UnicodeDecodeError:
        pass
    candidates = []
    for encoding in ("cp1251", "cp866", "koi8-r"):
        try:
            text = checked_text(content.decode(encoding))
        except (UnicodeDecodeError, ServiceError) as exc:
            if isinstance(exc, ServiceError) and exc.status_code == 413:
                raise
            continue
        score = _russian_score(text)
        if score > 0:
            candidates.append((score, text))
    if not candidates:
        raise ServiceError(422, "Не удалось определить кодировку TXT. Сохраните файл в UTF-8")
    return max(candidates, key=lambda item: item[0])[1]


def _xml(package: ZipFile, name: str) -> ElementTree.Element:
    raw = package.read(name)
    encoding = (
        "utf-16" if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    )
    text = raw.decode(encoding)
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I) or "\0" in text:
        raise ServiceError(422, "DOCX содержит запрещённые объявления XML")
    return ElementTree.fromstring(text)


def extract_docx(stream: BinaryIO) -> str:
    try:
        with ZipFile(stream) as package:
            entries = package.infolist()
            if (
                len(entries) > 2048
                or sum(info.file_size for info in entries) > 64 * 1024 * 1024
                or any(
                    info.file_size > MAX_TEXT_BYTES
                    for info in entries
                    if info.filename.lower().endswith(".xml")
                )
            ):
                raise ServiceError(413, "Распакованный DOCX превышает допустимый размер")
            names = {info.filename.lower() for info in entries}
            if len(names) != len(entries) or any(info.flag_bits & 1 for info in entries):
                raise ServiceError(422, "DOCX содержит повторяющиеся записи или зашифрован")
            if any(
                "vbaproject" in name or name.startswith(("word/embeddings/", "word/activex/"))
                for name in names
            ):
                raise ServiceError(
                    415, "DOCX с макросами или активными вложениями не поддерживается"
                )
            types = _xml(package, "[Content_Types].xml")
            main_types = {
                item.get("ContentType")
                for item in types
                if item.get("PartName") == "/word/document.xml"
            }
            if main_types != {
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
            }:
                raise ServiceError(415, "Требуется обычный документ DOCX без макросов")
            if any(
                any(
                    fragment in item.get("ContentType", "").lower()
                    for fragment in ("macroenabled", "vbaproject", "activex", "oleobject")
                )
                for item in types
            ):
                raise ServiceError(415, "DOCX содержит неподдерживаемое активное содержимое")
            root = _xml(package, "word/document.xml")
    except (
        BadZipFile,
        CompressionError,
        EOFError,
        KeyError,
        ElementTree.ParseError,
        UnicodeError,
        NotImplementedError,
        RuntimeError,
        ValueError,
    ) as exc:
        raise ServiceError(422, "Файл повреждён или не является корректным DOCX") from exc

    namespace = root.tag.removesuffix("document")
    if (
        namespace
        not in {
            "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}",
            "{http://purl.oclc.org/ooxml/wordprocessingml/main}",
        }
        or root.tag != namespace + "document"
    ):
        raise ServiceError(422, "В DOCX отсутствует основной документ Word")
    tags = {name: namespace + name for name in ("body", "p", "tr", "tc", "t", "tab", "br", "cr")}
    body = root.find(tags["body"])
    if body is None:
        raise ServiceError(422, "В DOCX отсутствует основной текст")

    def paragraph(element):
        chunks = []
        pending = list(reversed(element))
        while pending:
            node = pending.pop()
            if node.tag == tags["t"]:
                chunks.append(node.text or "")
            elif node.tag == tags["tab"]:
                chunks.append("\t")
            elif node.tag in {tags["br"], tags["cr"]}:
                chunks.append("\n")
            elif node.tag != tags["p"]:
                pending.extend(reversed(node))
        return "".join(chunks)

    blocks = []
    pending = list(reversed(body))
    while pending:
        node = pending.pop()
        if node.tag == tags["p"]:
            blocks.append(paragraph(node))
        elif node.tag == tags["tr"]:
            blocks.append(
                "\t".join(
                    "\n".join(paragraph(p) for p in cell.iter(tags["p"]))
                    for cell in node.findall(tags["tc"])
                )
            )
        else:
            pending.extend(reversed(node))
    return checked_text("\n".join(blocks))
