"""FIX-01: real decoding, disposable DB/FS, existing session store and CSRF."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from genealogy_api.models import AuthSession, User
from genealogy_api.session_cookies import cookie_name
from sqlalchemy import update
from test_database import empty_store as empty_store
from test_database import store as store
from test_uploads import api as api
from test_uploads import assert_empty, image_bytes, upload


@pytest.mark.parametrize(
    "extension,format",
    [
        ("png", "PNG"),
        ("jpg", "JPEG"),
        ("jpeg", "JPEG"),
        ("tif", "TIFF"),
        ("tiff", "TIFF"),
        ("webp", "WEBP"),
        ("bmp", "BMP"),
        ("JpG", "JPEG"),
    ],
)
def test_allowed_image_formats(api, extension, format):
    payload = image_bytes(format)
    response = upload(api, content=payload, filename="scan." + extension)
    assert response.status_code == 201, response.text
    image = api.client.get(response.json()["pages"][0]["image_url"])
    assert image.status_code == 200 and image.content == payload


@pytest.mark.parametrize(
    "filename,payload,message",
    [
        ("scan.pdf", b"%PDF-1.7", "Файл повреждён или не является корректным PDF"),
        ("scan.gif", image_bytes("GIF"), "Неподдерживаемый формат файла"),
        ("scan.exe", image_bytes(), "Неподдерживаемый формат файла"),
        ("scan.png", b"", "Файл пустой"),
        ("scan.png", b"not an image", "Файл повреждён или не является корректным изображением"),
        ("scan.png", image_bytes()[:40], "Файл повреждён или не является корректным изображением"),
        ("scan.jpg", image_bytes(), "Формат содержимого файла не соответствует расширению"),
        ("scan.tif", image_bytes("JPEG"), "Формат содержимого файла не соответствует расширению"),
        ("scan.bmp", image_bytes("WEBP"), "Формат содержимого файла не соответствует расширению"),
        (
            "scan.webp",
            image_bytes("BMP")[:-8],
            "Файл повреждён или не является корректным изображением",
        ),
    ],
)
def test_rejected_upload_has_no_document_or_ocr(api, filename, payload, message):
    api.app.state.settings = api.settings.model_copy(update={"auto_process_uploads": True})
    response = upload(api, filename=filename, content=payload)
    assert response.status_code in {415, 422}, response.text
    assert response.json() == {"error": message}
    assert_empty(api)


def browser_login(api):
    api.client.headers.pop("Authorization", None)
    api.client.base_url = "https://testserver"
    from auth_test_helpers import PASSWORD

    response = api.client.post(
        "/api/v1/auth/login",
        json={"login": "api-researcher", "password": PASSWORD},
        headers={"X-Session-Mode": "cookie"},
    )
    assert response.status_code == 200, response.text
    return response


def test_cookie_restores_in_fresh_client_and_logout_revokes_replay(api):
    response = browser_login(api)
    assert "access_token" not in response.json()
    header = response.headers["set-cookie"]
    for value in [
        "__Host-istoki_session=",
        "HttpOnly",
        "Secure",
        "SameSite=lax",
        "Max-Age=3600",
        "Path=/",
        "expires=",
    ]:
        assert value.lower() in header.lower()
    assert "Domain=" not in header
    captured = api.client.cookies.get(cookie_name(api.settings))
    with TestClient(api.app, base_url="https://testserver") as fresh:
        fresh.cookies.update(api.client.cookies)
        restored = fresh.get("/api/v1/auth/session")
        assert restored.status_code == 200
        assert restored.json() == response.json()
        assert fresh.get("/api/v1/documents").status_code == 200
        csrf = restored.json()["csrf_token"]
        result = fresh.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
        assert result.status_code == 204
        assert "Max-Age=0" in result.headers["set-cookie"]
        assert fresh.get("/api/v1/auth/me").status_code == 401
        assert fresh.get("/api/v1/documents").status_code == 401
    assert (
        api.client.get(
            "/api/v1/documents", headers={"Cookie": f"{cookie_name(api.settings)}={captured}"}
        ).status_code
        == 401
    )


def test_cookie_csrf_for_json_upload_and_logout(api):
    response = browser_login(api)
    csrf = response.json()["csrf_token"]
    for path in [
        "/api/v1/auth/logout",
        "/api/v1/documents",
        "/api/v1/documents/absent/pages",
        "/api/v1/documents/absent/process",
    ]:
        for headers in [{}, {"X-CSRF-Token": "forged"}]:
            assert api.client.post(path, headers=headers).status_code == 403
    assert api.client.get("/api/v1/auth/me").status_code == 200
    assert_empty(api)
    result = api.client.post(
        "/api/v1/documents",
        data={"kind": "metric_book", "title": "Valid"},
        files={"file": ("scan.png", image_bytes(), "image/png")},
        headers={"X-CSRF-Token": csrf},
    )
    assert result.status_code == 201, result.text


def test_expired_invalid_and_disabled_cookie_session(api):
    browser_login(api)
    with api.engine.begin() as connection:
        connection.execute(
            update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    for path in ["/api/v1/auth/session", "/api/v1/auth/me", "/api/v1/documents"]:
        assert api.client.get(path).status_code == 401
    assert (
        api.client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "old"}).status_code == 401
    )
    api.client.cookies.clear()
    api.client.cookies.set(cookie_name(api.settings), "invalid")
    assert api.client.get("/api/v1/auth/session").status_code == 401


def test_login_csrf_and_cors_do_not_grant_cookie_access(api):
    from auth_test_helpers import PASSWORD

    response = api.client.post(
        "/api/v1/auth/login",
        json={"login": "api-researcher", "password": PASSWORD},
        headers={"X-Session-Mode": "cookie", "Sec-Fetch-Site": "cross-site"},
    )
    assert response.status_code == 403 and "set-cookie" not in response.headers
    for origin in ["https://evil.invalid", api.settings.cors_origins[0]]:
        preflight = api.client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,x-session-mode",
            },
        )
        assert preflight.status_code == 400
        assert preflight.headers.get("access-control-allow-credentials") != "true"


def test_loopback_http_cookie_requires_explicit_setting(api):
    api.app.state.settings = api.settings.model_copy(update={"auth_cookie_secure": False})
    response = browser_login(api)
    assert "istoki_session_local=" in response.headers["set-cookie"]
    assert "Secure" not in response.headers["set-cookie"]


def test_disabled_cookie_and_csrf_from_another_session_are_rejected(api):
    first = browser_login(api).json()["csrf_token"]
    second = browser_login(api).json()["csrf_token"]
    assert first != second
    assert (
        api.client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": first}).status_code == 403
    )
    with api.engine.begin() as connection:
        connection.execute(update(User).values(is_active=False))
    assert api.client.get("/api/v1/auth/session").status_code == 401
    assert api.client.get("/api/v1/documents").status_code == 401


def test_invalid_addition_preserves_existing_pages_and_creates_no_ocr(api):
    from genealogy_api.models import Document, DocumentPage, ProcessingJob, StoredFile
    from test_uploads import count, objects

    doc = upload(api).json()
    api.app.state.settings = api.settings.model_copy(update={"auto_process_uploads": True})
    response = upload(
        api,
        content=image_bytes("JPEG"),
        filename="scan.png",
        url=f"/api/v1/documents/{doc['id']}/pages",
        fields={"page_number": "2"},
    )
    assert response.status_code == 415
    assert count(api, Document) == count(api, DocumentPage) == count(api, StoredFile) == 1
    assert count(api, ProcessingJob) == 0
    assert len(objects(api)) == 1
    assert not list((api.root / ".staging").glob("*"))
    assert not list((api.root / ".pending").glob("*"))


@pytest.mark.parametrize("forwarded", ["http", "https"])
def test_https_proxy_cookie_stays_secure_on_plain_backend_http(api, forwarded):
    from auth_test_helpers import PASSWORD

    api.client.headers.pop("Authorization", None)
    response = api.client.post(
        "/api/v1/auth/login",
        json={"login": "api-researcher", "password": PASSWORD},
        headers={"X-Session-Mode": "cookie", "X-Forwarded-Proto": forwarded},
    )
    assert response.status_code == 200
    assert "Secure" in response.headers["set-cookie"]
    assert "__Host-istoki_session=" in response.headers["set-cookie"]
    # An HTTP connection cannot send the Secure credential, regardless of forwarded headers.
    assert api.client.get("/api/v1/auth/session").status_code == 401


@pytest.mark.parametrize(
    "format,extension",
    [("PNG", "png"), ("JPEG", "jpg"), ("TIFF", "tiff"), ("WEBP", "webp"), ("BMP", "bmp")],
)
def test_decoded_upload_reaches_existing_ocr_input_conversion(
    api, tmp_path, monkeypatch, format, extension
):
    """Real upload/decoder/adapter conversion; only weights and inference are stubbed."""
    from genealogy_ocr import adapters
    from genealogy_ocr.data import Sample
    from PIL import Image
    from test_uploads import objects

    payload = image_bytes(format)
    response = upload(api, content=payload, filename="scan." + extension)
    assert response.status_code == 201
    original = response.json()["pages"][0]["original_file"]
    stored = objects(api)[0]
    sample = Sample.model_validate(
        {
            "schema_version": "1.0",
            "image_id": "upload-input-test",
            "language": "ru",
            "script": "unknown",
            "orthography": "unknown",
            "synthetic": True,
            "document_type": "metric_book",
            "page_number": 1,
            "image": {"path": stored.name, "sha256": original["sha256"], "width": 8, "height": 8},
            "source": {"description": "Synthetic upload format compatibility; no model inference"},
            "quality": {"assessment": "unknown"},
            "transcript": {"status": "missing_reference", "original_text": None},
        }
    )
    calls = []

    def backend(config, image_path, weights, work):
        with Image.open(image_path) as image:
            assert image.format == "PNG" and image.mode == "RGB" and image.size == (8, 8)
        calls.append(image_path.name)
        return {
            "engine_version": "synthetic-no-inference",
            "device": "cpu",
            "text": "Synthetic",
            "fragments": [],
        }

    monkeypatch.setattr(
        adapters, "weight_inventory", lambda *_: (tmp_path, {"synthetic": "0" * 64})
    )
    monkeypatch.setattr(adapters, "tesseract", backend)
    result = adapters.run_ocr(
        sample, api.root, adapters.EngineConfig(engine="tesseract", weights="unused"), tmp_path
    )
    assert result.status == "success", result.errors
    assert calls == ["input.png"]
    assert result.image_sha256 == original["sha256"]
    assert stored.read_bytes() == payload
