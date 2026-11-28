"""Opt-in isolated container checks. Never starts a service or connects to a DB."""

import os
import subprocess

import pytest


@pytest.mark.parametrize("runtime", ["API", "RAPIDOCR"])
def test_image_is_readable_by_api_and_alembic(runtime):
    image = os.getenv(f"GENEALOGY_{runtime}_DOCKER_IMAGE")
    if not image:
        pytest.skip(f"Set GENEALOGY_{runtime}_DOCKER_IMAGE to a locally built image")
    script = r"""
import os
import subprocess
import sys
from importlib.util import find_spec
from shutil import which
from pathlib import Path
from alembic.config import Config
from alembic.script import ScriptDirectory
import genealogy_api.main
import genealogy_api.worker
import genealogy_ocr.api

assert os.getuid() == 10001
for name in ("natasha", "yargy", "gliner2", "torch", "transformers", "paddleocr", "easyocr"):
    assert find_spec(name) is None, name
for directory in ('/app', '/opt/genealogy-ocr', '/opt/genealogy-extraction', '/opt/genealogy-matching'):
    files = list(Path(directory).rglob('*.py'))
    assert files, directory
    for path in files:
        path.read_bytes()
config = os.environ['ALEMBIC_CONFIG_PATH']
assert ScriptDirectory.from_config(Config(config)).get_heads()
subprocess.run([sys.executable, '-m', 'alembic', '-c', config, 'heads'], check=True, timeout=30)
if sys.argv[1] == 'RAPIDOCR':
    import rapidocr
    import onnxruntime
    assert 'CPUExecutionProvider' in onnxruntime.get_available_providers()
else:
    assert find_spec("rapidocr") is None and find_spec("onnxruntime") is None
    assert which("tesseract") is None
"""
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,size=512m",
            "--entrypoint",
            "python",
            image,
            "-c",
            script,
            runtime,
        ],
        capture_output=True,
        text=True,
        shell=False,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
