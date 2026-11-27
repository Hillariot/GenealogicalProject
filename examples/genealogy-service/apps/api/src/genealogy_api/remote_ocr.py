"""Opt-in private GPU-node OCR transport, preserving the existing PageOutcome contract."""

import hashlib
import json
import secrets
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from genealogy_ocr.adapters import EngineConfig
from genealogy_ocr.api import OCRService
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Result

ENGINE_IDS = {
    "manuscript": "gpu-node-manuscript",
    "crnn": "gpu-node-crnn",
    "kansallis": "gpu-node-kansallis",
}


def remote_catalog(settings):
    engine = settings.ocr_node_engine
    return {
        "gpu-" + engine: {
            "adapter": {
                "engine": ENGINE_IDS[engine],
                "weights": "remote",
                "device": "cuda:0",
                "input_scope": "page" if engine == "manuscript" else "line",
                "timeout_seconds": settings.ocr_page_timeout_seconds,
            }
        }
    }


def recognize_remote_page(settings, page, work: Path):
    """Only configured page-scope engine works on a full page; line engines need upstream cropping."""
    catalog = remote_catalog(settings)
    profile = Profile.model_validate(catalog[page.model])
    if settings.ocr_node_engine != "manuscript":
        raise ValueError(
            "Full-page pipeline supports only remote Manuscript; line OCR needs segmentation"
        )
    token = settings.ocr_node_token.get_secret_value()
    origin = settings.ocr_node_url.rstrip("/")
    started = time.monotonic()

    def executor(sample, image_root, config: EngineConfig, weights_root):
        image = image_root / sample.image.path
        raw = image.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sample.image.sha256:
            raise ValueError("Remote OCR source SHA-256 mismatch")
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError("GPU-node image limit 32 MiB")
        boundary = "istoki" + secrets.token_hex(18)
        body = (
            (
                "--" + boundary + "\r\n"
                'Content-Disposition: form-data; name="file"; filename="page.png"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode()
            + raw
            + ("\r\n--" + boundary + "--\r\n").encode()
        )
        request = Request(
            origin + "/v1/ocr/manuscript",
            data=body,
            method="POST",
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "multipart/form-data; boundary=" + boundary,
                "Accept": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=settings.ocr_page_timeout_seconds) as response:
                if response.status != 200:
                    raise RuntimeError("Unexpected GPU-node status")
                payload = response.read(2 * 1024 * 1024 + 1)
        except (HTTPError, URLError, TimeoutError) as exc:
            raise ConnectionError("GPU-node OCR is unavailable") from exc
        if len(payload) > 2 * 1024 * 1024:
            raise ValueError("GPU-node response too large")
        decoded = json.loads(payload)
        if decoded.get("engine") != "manuscript" or decoded.get("scope") != "page":
            raise ValueError("Unexpected GPU-node engine or scope")
        recognized = decoded.get("text")
        if not isinstance(recognized, str):
            raise ValueError("GPU-node response missing text")
        return Result(
            schema_version="1.0",
            engine=config.engine,
            model_id=config.model_id,
            model_version=str(decoded.get("model_version") or "gpu-node-unversioned"),
            image_id=sample.image_id,
            image_sha256=sample.image.sha256,
            synthetic=sample.synthetic,
            recognized_text=recognized,
            regions=[],
            runtime={"seconds": time.monotonic() - started, "includes_model_loading": False},
            device={"kind": "cuda", "name": config.device},
            configuration={
                "transport": "private-gpu-node",
                "engine": "manuscript",
                "geometry": "not_provided",
                "remote_version": decoded.get("model_version"),
            },
            status="success",
            errors=[],
        )

    return OCRService(work, work, {page.model: profile}, executor=executor).recognize_page(page)
