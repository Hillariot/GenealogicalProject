"""Audit an optional original DOCX before using its excerpts as reference data."""

import hashlib
import re
from xml.etree import ElementTree
from zipfile import ZipFile

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_XML = 8 * 1024 * 1024


def _part(package, name):
    part = package.getinfo(name)
    if part.file_size > MAX_XML:
        raise ValueError("DOCX reference XML exceeds the supported size")
    raw = package.read(part)
    text = raw.decode("utf-16" if raw[:2] in {b"\xff\xfe", b"\xfe\xff"} else "utf-8-sig")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("DOCX reference XML contains a forbidden declaration")
    return ElementTree.fromstring(text)


def _property(element, paths):
    node = element.find(paths, {"w": W[1:-1]}) if element is not None else None
    return node.get(W + "val") if node is not None else None


def numbered_paragraphs(path, expected_sha256):
    """Return 1-based Word paragraph positions with a nonzero numbering instance."""
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected_sha256:
            raise ValueError("DOCX does not match the reviewed reference checksum")
        stream.seek(0)
        with ZipFile(stream) as package:
            document = _part(package, "word/document.xml")
            styles = {}
            if "word/styles.xml" in package.namelist():
                for style in _part(package, "word/styles.xml").iter(W + "style"):
                    styles[style.get(W + "styleId")] = style
    if document.tag != W + "document":
        raise ValueError("Unsupported Word document namespace in reference audit")
    numbered = set()
    for index, paragraph in enumerate(document.iter(W + "p"), 1):
        number = _property(paragraph, "w:pPr/w:numPr/w:numId")
        style = _property(paragraph, "w:pPr/w:pStyle")
        seen = set()
        while number is None and style in styles and style not in seen:
            seen.add(style)
            number = _property(styles[style], "w:pPr/w:numPr/w:numId")
            style = _property(styles[style], "w:basedOn")
        if number and number.isdecimal() and int(number):
            numbered.add(index)
    return numbered
