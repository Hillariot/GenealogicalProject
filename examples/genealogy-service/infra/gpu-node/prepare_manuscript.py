#!/usr/bin/env python3
"""Populate the exact Manuscript OCR registry assets from the pinned upstream release.

No OCR weights are committed to this repository. Downloads are verified by
size and SHA-256 against the pinned upstream registry before activation.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

UPSTREAM_REVISION = "1325a4d91295a31d24991f20495c2a759957fd91"
UPSTREAM_REGISTRY = (
    "https://raw.githubusercontent.com/konstantinkozhin/manuscript-ocr/"
    + UPSTREAM_REVISION
    + "/registry.json"
)
MODEL_NAMES = ("east_50_g1", "trba_base_g1")
MAX_REGISTRY_BYTES = 8 * 1024 * 1024
ROOT = Path(os.environ.get("MANUSCRIPT_HOME", str(Path.home() / ".manuscript"))).expanduser()


def checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def verified(path: Path, artifact: dict) -> bool:
    return (
        path.is_file()
        and not path.is_symlink()
        and path.stat().st_size == artifact["size"]
        and checksum(path) == artifact["sha256"]
    )


def fetch_artifact(dest: Path, artifact: dict) -> None:
    if verified(dest, artifact):
        print(f"Verified cached: {dest.name}", flush=True)
        return
    if dest.exists() or dest.is_symlink():
        raise RuntimeError(f"Existing file has wrong digest; inspect before replacing: {dest}")

    legacy = ROOT / "weights" / artifact["filename"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".istoki-", suffix=".part", dir=dest.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        if verified(legacy, artifact):
            shutil.copyfile(legacy, temp)
        else:
            url = next(
                (u for u in artifact["urls"] if u.startswith("https://")),
                None,
            )
            if not url:
                raise RuntimeError(f"No trusted HTTPS URL for {dest.name}")
            print(f"Downloading: {dest.name}", flush=True)
            with urlopen(url, timeout=90) as response, temp.open("wb") as output:
                remaining = artifact["size"]
                while chunk := response.read(min(1024 * 1024, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError(f"Upstream file larger than expected: {dest.name}")
                    output.write(chunk)
        if not verified(temp, artifact):
            raise ValueError(f"SHA256/size verification failed: {dest.name}")
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def main() -> None:
    from manuscript.models.registry import Registry

    with urlopen(UPSTREAM_REGISTRY, timeout=45) as response:
        raw = response.read(MAX_REGISTRY_BYTES + 1)
    if len(raw) > MAX_REGISTRY_BYTES:
        raise ValueError("Upstream registry too large")
    catalog = json.loads(raw)
    if not isinstance(catalog.get("models"), dict):
        raise ValueError("Malformed Manuscript model registry")
    selected = {}
    for name in MODEL_NAMES:
        entry = catalog["models"].get(name)
        if not isinstance(entry, dict):
            raise ValueError(f"Registry missing model {name}")
        selected[name] = entry
        directory = ROOT / "models" / name
        for role, artifact in entry["artifacts"].items():
            if artifact is None or not artifact.get("required", True):
                continue
            fetch_artifact(directory / artifact["filename"], artifact)
        manifest = {"id": name, **entry}
        (directory / "model.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    cache = Registry(root=ROOT)
    cache.cache.parent.mkdir(parents=True, exist_ok=True)
    cached = {"schema_version": 1, "models": selected, "_sources": cache.sources}
    tmp = cache.cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(cached, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cache.cache)
    print("Manuscript OCR: two registry models verified and installed.", flush=True)


if __name__ == "__main__":
    main()
