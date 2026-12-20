"""Real PDF rasterization, transaction rollback, retained originals and access control."""

from io import BytesIO
from pathlib import Path

import pytest
from genealogy_api.models import DocumentPage, StoredFile, User
from genealogy_api.service_errors import ServiceError
from PIL import Image
from sqlalchemy import select, update
from test_database import empty_store as empty_store
from test_database import store as store
from test_uploads import api as api
from test_uploads import assert_empty, count, objects, upload


def pdf_bytes(colors=("red", "blue"), size=(8, 8)):
    images = [Image.new("RGB", size, color) for color in colors]
    try:
        output = BytesIO()
        images[0].save(output, format="PDF", save_all=True, append_images=images[1:], resolution=72)
        return output.getvalue()
    finally:
        for image in images:
            image.close()


@pytest.mark.parametrize("colors", [("red",), ("red", "blue")])
def test_pdf_order_images_original_and_delete(api, colors):
    source = pdf_bytes(colors)
    response = upload(api, content=source, filename="book.PDF")
    assert response.status_code == 201, response.text
    document = response.json()
    assert [page["page_number"] for page in document["pages"]] == list(range(1, len(colors) + 1))
    for page, color in zip(document["pages"], colors, strict=True):
        assert page["original_file"]["mime_type"] == "image/png"
        image = api.client.get(page["image_url"])
        with Image.open(BytesIO(image.content)) as decoded:
            red, _, blue = decoded.convert("RGB").getpixel((0, 0))
            assert (red > blue) == (color == "red")
        original = api.client.get(page["pdf_original_url"])
        assert original.status_code == 200
        assert original.content == source
        assert original.headers["content-type"] == "application/pdf"
        assert "attachment" in original.headers["content-disposition"]
    assert len(objects(api)) == len(colors) + 1
    assert api.client.delete("/api/v1/documents/" + document["id"]).status_code == 200
    assert not objects(api)
    assert count(api, StoredFile) == 0


@pytest.mark.parametrize("content", [b"%PDF-1.7\ntruncated", b"not pdf", b""])
def test_invalid_pdf_leaves_no_rows_or_files(api, content):
    result = upload(api, content=content, filename="broken.pdf")
    assert result.status_code in {415, 422}
    assert_empty(api)


def test_real_password_protected_pdf_is_rejected(api):
    # Synthetic, blank standard-security PDF; passwords are fixture-user/fixture-owner.
    source = (Path(__file__).parent / "fixtures/password-protected.pdf").read_bytes()
    result = upload(api, content=source, filename="protected.pdf")
    assert result.status_code == 422, result.text
    assert "защищён паролем" in result.json()["error"]
    assert_empty(api)


@pytest.mark.parametrize("limit", ["max_pdf_pages", "max_pdf_total_pixels", "max_image_dimension"])
def test_pdf_limits_are_atomic(api, limit):
    setattr(api.settings, limit, 1)
    result = upload(api, content=pdf_bytes(), filename="large.pdf")
    assert result.status_code == 413, result.text
    assert_empty(api)


def test_append_pdf_conflict_and_complete_sequence(api):
    existing = upload(api).json()
    url = f"/api/v1/documents/{existing['id']}/pages"
    before = len(objects(api))
    result = upload(
        api, url=url, fields={"page_number": "1"}, content=pdf_bytes(), filename="book.pdf"
    )
    assert result.status_code == 409, result.text
    assert count(api, DocumentPage) == 1
    assert len(objects(api)) == before
    result = upload(
        api, url=url, fields={"page_number": "2"}, content=pdf_bytes(), filename="book.pdf"
    )
    assert result.status_code == 201, result.text
    assert result.json()["page_number"] == 2
    pages = api.client.get(url).json()
    assert [page["page_number"] for page in pages] == [1, 2, 3]


def test_pdf_publication_failure_rolls_back_every_file(api, monkeypatch):
    publish = api.storage.publish
    calls = 0

    def fail(staged):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise ServiceError(503, "injected publication failure")
        publish(staged)

    monkeypatch.setattr(api.storage, "publish", fail)
    result = upload(api, content=pdf_bytes(), filename="book.pdf")
    assert result.status_code == 503
    assert_empty(api)


def test_pdf_private_source_uses_page_access_policy(api):
    result = upload(
        api,
        content=pdf_bytes(),
        filename="book.pdf",
        fields={"title": "Private PDF", "kind": "other", "visibility": "private"},
    )
    assert result.status_code == 201, result.text
    page = result.json()["pages"][0]
    assert api.client.get(page["pdf_original_url"]).status_code == 200
    with api.engine.begin() as connection:
        # Reassign only in this test to exercise a genuinely invisible document.
        from genealogy_api.models import Document

        connection.execute(
            User.__table__.insert().values(id="other-owner", login="other", role="researcher")
        )
        connection.execute(update(Document).values(owner_id="other-owner"))
    assert api.client.get(page["pdf_original_url"]).status_code == 404
    assert api.client.get(page["image_url"]).status_code == 404


def test_pdf_timeout_discards_temporary_input(api, monkeypatch):
    import subprocess

    import genealogy_api.pdf_upload as pdf

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("renderer", 1)

    monkeypatch.setattr(pdf.subprocess, "run", timeout)
    result = upload(api, content=pdf_bytes(), filename="book.pdf")
    assert result.status_code == 422
    assert "слишком много времени" in result.json()["error"]
    assert_empty(api)


def test_pdf_uses_existing_automatic_queue(api):
    import asyncio

    from genealogy_api.models import JobOutbox, ProcessingJob
    from genealogy_api.services.queue import JobQueueService

    api.settings.auto_process_uploads = True
    result = upload(api, content=pdf_bytes(), filename="book.pdf")
    assert result.status_code == 201, result.text
    assert count(api, ProcessingJob) == 1
    with api.engine.connect() as connection:
        assert connection.scalar(select(ProcessingJob.document_id)) == result.json()["id"]
        delivery_id = connection.scalar(select(JobOutbox.id))
    api.settings.processing_enabled = True
    service = JobQueueService(api.database, api.storage, api.settings)
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        claimed = runner.run(service.claim(delivery_id))
    assert claimed is not None
    assert claimed[4] == tuple(page["id"] for page in result.json()["pages"])
