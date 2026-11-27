"""Offline protocol and response contract tests for the private GPU Gateway."""

import asyncio
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from genealogy_api import remote_ocr
from genealogy_api.config import Settings
from genealogy_ocr.api import PageOutcome, PageRequest
from PIL import Image

NODE = "http://gpu-gateway.invalid:18102"
TOKEN = "synthetic-test-only-" + "x" * 32
HANDLER = "genealogy_api.pipeline:process"


def remote_settings(**overrides):
    values = {
        "postgres_password": "synthetic-test-password",
        "processing_enabled": True,
        "processing_handler": HANDLER,
        "ocr_node_url": NODE,
        "ocr_node_token": TOKEN,
    }
    return Settings(_env_file=None, **(values | overrides))


def install_transport(monkeypatch, handler):
    async_client = httpx.AsyncClient

    def create_client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return async_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(remote_ocr.httpx, "AsyncClient", create_client)


def gateway_page(text="Кириллица", **overrides):
    return {
        "engine": "manuscript",
        "scope": "page",
        "model_version": "gpu-fixture",
        "text": text,
    } | overrides


@pytest.fixture
def page(tmp_path):
    image = BytesIO()
    Image.new("RGB", (8, 8)).save(image, format="PNG")
    raw = image.getvalue()
    (tmp_path / "image").write_bytes(raw)
    return PageRequest(
        processing_id="process-1",
        source_ids={"source_id": "archive-1", "document_id": "document-1", "page_id": "page-1"},
        image_id="image-1",
        image={"path": "image", "sha256": sha256(raw).hexdigest(), "width": 8, "height": 8},
        document_type="metric_book",
        page_number=1,
        source={"description": "Synthetic scan"},
        model=remote_ocr.REMOTE_PROFILE,
    )


def test_gateway_request_and_result_contract(page, tmp_path, monkeypatch):
    def gateway(request):
        assert str(request.url) == NODE + "/v1/ocr/manuscript"
        assert request.method == "POST"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["Content-Type"].startswith("multipart/form-data; boundary=")
        assert b'name="file"; filename="page"' in request.content
        assert (tmp_path / "image").read_bytes() in request.content
        assert b"Synthetic scan" not in request.content
        return httpx.Response(200, json=gateway_page("  Кириллица\nСтрока  "))

    install_transport(monkeypatch, gateway)
    outcome = asyncio.run(
        remote_ocr.recognize_remote_page(remote_settings(), page, tmp_path.resolve())
    )
    wire = outcome.model_dump_json()
    assert TOKEN not in wire and NODE not in wire
    roundtrip = PageOutcome.model_validate_json(wire)
    assert roundtrip.request == page
    result = roundtrip.attempts[0].result
    assert result.model_version == "gpu-fixture" and result.device.kind == "cuda"
    assert result.recognized_text == "  Кириллица\nСтрока  "
    assert result.regions == []
    projected = roundtrip.to_ocr_page_result()
    assert projected.provider == "gpu-node-manuscript"
    assert [fragment.text for fragment in projected.fragments] == ["  Кириллица", "Строка  "]
    assert all(
        fragment.bbox is None and fragment.confidence is None for fragment in projected.fragments
    )


@pytest.mark.parametrize(
    ("upstream", "code", "failure_kind"),
    [
        (401, "OCR_NODE_AUTH", "unclassified_failure"),
        (403, "OCR_NODE_AUTH", "unclassified_failure"),
        (307, "OCR_NODE_REJECTED", "unclassified_failure"),
        (413, "OCR_NODE_REJECTED", "unclassified_failure"),
        (429, "OCR_NODE_UNAVAILABLE", "technical_failure"),
        (503, "OCR_NODE_UNAVAILABLE", "technical_failure"),
        (504, "timeout", "technical_failure"),
        ("connect", "OCR_NODE_UNAVAILABLE", "technical_failure"),
        ("timeout", "timeout", "technical_failure"),
        (b"{broken", "OCR_NODE_INVALID_OUTPUT", "input_or_contract_failure"),
        (b"[]", "OCR_NODE_INVALID_OUTPUT", "input_or_contract_failure"),
        ({"scope": "line"}, "OCR_NODE_INVALID_OUTPUT", "input_or_contract_failure"),
        ({"engine": "crnn"}, "OCR_NODE_INVALID_OUTPUT", "input_or_contract_failure"),
        ({"text": 42}, "OCR_NODE_INVALID_OUTPUT", "input_or_contract_failure"),
        ({"model_version": None}, "OCR_NODE_INVALID_OUTPUT", "input_or_contract_failure"),
        ("oversize", "OCR_NODE_INVALID_OUTPUT", "input_or_contract_failure"),
    ],
)
def test_gateway_failures(page, tmp_path, monkeypatch, upstream, code, failure_kind):
    calls = []

    def gateway(request):
        calls.append(request.url)
        if upstream == "connect":
            raise httpx.ConnectError(TOKEN, request=request)
        if upstream == "timeout":
            raise httpx.ReadTimeout(TOKEN, request=request)
        if type(upstream) is int:
            return httpx.Response(
                upstream, headers={"Location": "http://other.invalid"}, text=TOKEN
            )
        if upstream == "oversize":
            return httpx.Response(200, content=b"x" * (remote_ocr.MAX_RESPONSE_BYTES + 1))
        if isinstance(upstream, bytes):
            return httpx.Response(200, content=upstream)
        return httpx.Response(200, json=gateway_page(**upstream))

    install_transport(monkeypatch, gateway)
    outcome = asyncio.run(
        remote_ocr.recognize_remote_page(remote_settings(), page, tmp_path.resolve())
    )
    assert len(calls) == 1
    assert outcome.status == "failed"
    attempt = outcome.attempts[0]
    assert attempt.failure_kind == failure_kind
    assert attempt.result.recognized_text is None
    assert [e.code for e in attempt.result.errors] == [code]
    assert TOKEN not in outcome.model_dump_json()


def test_total_gateway_timeout_cancels_request(page, tmp_path, monkeypatch):
    cancelled = asyncio.Event()

    async def gateway(request):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    install_transport(monkeypatch, gateway)
    outcome = asyncio.run(
        remote_ocr.recognize_remote_page(
            remote_settings(ocr_page_timeout_seconds=1), page, tmp_path.resolve()
        )
    )
    assert cancelled.is_set()
    assert outcome.attempts[0].result.errors[0].code == "timeout"


def test_changed_original_is_not_sent(page, tmp_path, monkeypatch):
    request = AsyncMock()
    install_transport(monkeypatch, request)
    (tmp_path / "image").write_bytes(b"changed")
    outcome = asyncio.run(
        remote_ocr.recognize_remote_page(remote_settings(), page, tmp_path.resolve())
    )
    request.assert_not_called()
    assert outcome.attempts[0].result.errors[0].code == "OCR_NODE_REJECTED"


@pytest.mark.parametrize(
    "origin",
    [
        "https://gpu.invalid",
        "http://someone:pass@gpu.invalid",
        NODE + "/v1",
        NODE + "?",
        NODE + ":bad",
    ],
)
def test_node_url_must_be_http_origin(origin):
    with pytest.raises(ValueError, match="OCR_NODE_URL") as exc:
        remote_settings(ocr_node_url=origin)
    assert "synthetic-test-password" not in str(exc.value)
    assert TOKEN not in str(exc.value)


def test_compose_shares_processing_mode_with_readers_and_passes_token_only_to_worker():
    infra = Path(__file__).resolve().parents[3] / "infra"
    services = yaml.safe_load((infra / "compose.yaml").read_text(encoding="utf-8"))["services"]
    for name in ("api", "worker", "dispatcher"):
        assert services[name]["environment"]["OCR_NODE_URL"] == "${OCR_NODE_URL:-}"
    assert services["worker"]["environment"]["OCR_NODE_TOKEN"] == "${OCR_NODE_TOKEN:-}"
    assert all(
        "OCR_NODE_TOKEN" not in services[name]["environment"] for name in ("api", "dispatcher")
    )
    assert services["worker"]["depends_on"] == services["api"]["depends_on"]
    assert services["worker"]["build"]["target"] == "${BACKEND_TARGET:-default}"
