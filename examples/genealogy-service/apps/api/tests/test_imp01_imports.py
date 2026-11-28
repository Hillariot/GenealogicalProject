"""Local SQLite and filesystem coverage for text and GEDCOM ingestion."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from genealogy_api.models import Document, MatchDecision, MatchingMention, RelationDecision
from genealogy_api.pipeline import process
from genealogy_extraction import BaselineExtractor
from test_database import empty_store as empty_store
from test_database import store as store
from test_queue import deliveries, run
from test_results import api as api
from test_results import context
from test_results import q as q
from test_results import r as r
from test_uploads import count, objects, upload

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
DOCS = "/api/v1/documents"


@pytest.fixture
def redis_endpoint():
    return None, False


def docx(*, active=False):
    name = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    files = {
        "[Content_Types].xml": f'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="{name}"/></Types>',
        "word/document.xml": """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
            <w:body>
            <w:p><w:r><w:t>Петров Иван Петрович родился 1860 года.</w:t></w:r></w:p>
            <w:p><w:r><w:t>Вторая строка</w:t></w:r></w:p>
            <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Город</w:t></w:r></w:p></w:tc>
            <w:tc><w:p><w:r><w:t>Москва</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
            </w:body></w:document>""",
    }
    if active:
        files["word/vbaProject.bin"] = b"data"
    target = BytesIO()
    with ZipFile(target, "w") as package:
        for path, value in files.items():
            package.writestr(path, value)
    return target.getvalue()


def results(r, document_id):
    response = r.client.get(f"{DOCS}/{document_id}/results")
    assert response.status_code == 200, response.text
    return {item["kind"]: item for item in response.json()["artifacts"]}


def test_docx_upload_passes_text_to_existing_pipeline_without_ocr(r, monkeypatch):
    r.results.settings = r.service.settings = r.settings.model_copy(
        update={"nlp_extraction_enabled": True}
    )

    def unexpected(*args, **kwargs):
        raise AssertionError("Text input must not enter OCR")

    monkeypatch.setattr("genealogy_api.pipeline.recognize_page", unexpected)
    monkeypatch.setattr(
        "genealogy_api.pipeline.extraction_provider", lambda settings: BaselineExtractor()
    )
    raw = docx()
    response = upload(r, content=raw, filename="archive.docx")
    assert response.status_code == 201, response.text
    document = response.json()
    doc_id, page = document["id"], document["pages"][0]
    assert page["image_url"] is None
    text = "Петров Иван Петрович родился 1860 года.\nВторая строка\nГород\tМосква"
    saved = results(r, doc_id)["source_text"]
    assert saved["payload"]["data"]["text"] == text
    original = r.client.get(f"{DOCS}/{doc_id}/pages/{page['id']}/original")
    assert original.content == raw and original.headers["content-disposition"].startswith(
        "attachment"
    )
    assert r.client.get(f"{DOCS}/{doc_id}/pages/{page['id']}/image").status_code == 415

    response = r.client.post(f"{DOCS}/{doc_id}/process", json={"kind": "integration"})
    assert response.status_code == 202, response.text
    delivery = deliveries(r)[0]

    async def execute():
        claim = await r.service.claim(delivery)
        assert claim is not None
        return await process(context(r, claim))

    assert run(execute()).stage == "extraction"
    artifacts = results(r, doc_id)
    assert "recognition" not in artifacts
    extracted = artifacts["extraction"]
    assert extracted["parent_version_id"] == saved["id"]
    assert extracted["payload"]["data"]["request"]["text"] == text
    assert extracted["payload"]["data"]["mentions"][0]["name"]["value"] == "Петров Иван Петрович"


@pytest.mark.parametrize("codec", ["utf-8", "utf-16", "cp1251", "koi8-r", "cp866"])
def test_txt_preserves_russian_text_and_line_breaks(r, codec):
    text = "Иван Петрович родился в Астрахани.\r\n\r\nВторая строка.\t"
    raw = text.encode(codec)
    response = upload(r, content=raw, filename="notes.TXT")
    assert response.status_code == 201, response.text
    document = response.json()
    assert results(r, document["id"])["source_text"]["payload"]["data"]["text"] == text
    assert len(objects(r)) == 1 and objects(r)[0].read_bytes() == raw


def gedcom(version="5.5.1"):
    header = f"0 HEAD\n1 GEDC\n2 VERS {version}\n"
    if version.startswith("5."):
        header += "1 CHAR UTF-8\n"
    return (
        header
        + """0 @I1@ INDI
1 NAME Иван /Петров/
1 BIRT
2 DATE 12 MAR 1870
2 PLAC Астрахань
0 @I2@ INDI
1 NAME Анна /Сидорова/
0 @I3@ INDI
1 NAME Павел /Петров/
1 FAMC @F1@
2 PEDI birth
0 @I4@ INDI
1 NAME Мария /Петрова/
1 FAMC @F1@
2 PEDI adopted
0 @F1@ FAM
1 HUSB @I1@
1 WIFE @I2@
1 CHIL @I3@
1 CHIL @I4@
1 MARR
2 DATE ABT 1890
2 PLAC Астрахань
0 TRLR
"""
    ).encode()


def test_gedcom_preview_confirmation_and_relationships(r):
    original = gedcom()
    preview_url = f"{DOCS}/gedcom/preview"
    confirm_url = f"{DOCS}/gedcom/confirm"
    preview = upload(r, content=original, filename="family.ged", fields={}, url=preview_url)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["version"] == "5.5.1"
    assert [item["source_id"] for item in plan["people"]] == ["@I1@", "@I2@", "@I3@", "@I4@"]
    assert plan["people"][0]["events"] == [
        {"kind": "birth", "date": "12 MAR 1870", "place": "Астрахань"}
    ]
    assert [link["kind"] for link in plan["relationships"]] == [
        "spouse",
        "parent",
        "parent",
        "adoptive_parent",
        "adoptive_parent",
    ]
    assert count(r, Document) == count(r, MatchingMention) == 0
    assert not objects(r)

    fields = {"title": "Семья Петровых", "kind": "other", "preview_sha256": plan["sha256"]}
    stale = upload(
        r, content=gedcom("7.0"), filename="family.gedcom", fields=fields, url=confirm_url
    )
    assert stale.status_code == 409
    assert count(r, Document) == 0

    confirmed = upload(r, content=original, filename="family.ged", fields=fields, url=confirm_url)
    assert confirmed.status_code == 201, confirmed.text
    doc_id = confirmed.json()["id"]
    assert (
        upload(r, content=original, filename="family.ged", fields=fields, url=confirm_url).json()[
            "id"
        ]
        == doc_id
    )
    assert count(r, MatchingMention) == 4
    assert count(r, RelationDecision) == 5
    assert count(r, MatchDecision) == 0
    data = results(r, doc_id)["extraction"]["payload"]
    assert set(data["gedcom"]["person_ids"]) == {"@I1@", "@I2@", "@I3@", "@I4@"}
    assert any(f["value"]["value"] == "1870-03-12" for f in data["data"]["facts"])
    response = r.client.get("/api/v1/relationships", params={"document_id": doc_id})
    assert response.status_code == 200, response.text
    saved = response.json()["items"]
    assert len(saved) == 5 and all(
        item["current"] and item["status"] == "confirmed" for item in saved
    )
    assert all(item["result"]["gedcom"]["family_id"] == "@F1@" for item in saved)
    spouse = next(item for item in saved if item["type"] == "spouse")
    assert spouse["relationship"]["date"]["precision"] == "approximate"
    assert spouse["result"]["gedcom"]["place"] == "Астрахань"
    assert (
        r.client.post(f"{DOCS}/{doc_id}/process", json={"kind": "integration"}).status_code == 409
    )
    assert r.client.delete(f"{DOCS}/{doc_id}").status_code == 200


@pytest.mark.parametrize("version", ["5.5", "7.0.1"])
def test_gedcom_version_preview(r, version):
    response = upload(
        r,
        content=gedcom(version),
        filename="family.gedcom",
        fields={},
        url=f"{DOCS}/gedcom/preview",
    )
    assert response.status_code == 200, response.text
    assert response.json()["version"] == version


@pytest.mark.parametrize(
    ("filename", "raw", "expected"),
    [
        ("fake.docx", b"invalid zip", 422),
        ("active.docx", docx(active=True), 415),
        ("broken.txt", b"\xef\xbb\xbf\xd0", 422),
        ("binary.txt", b"abc\x00def", 422),
        ("unconfirmed.ged", gedcom(), 415),
    ],
)
def test_damaged_or_unconfirmed_upload_leaves_no_document(r, filename, raw, expected):
    response = upload(r, content=raw, filename=filename)
    assert response.status_code == expected, response.text
    assert count(r, Document) == 0 and not objects(r)
