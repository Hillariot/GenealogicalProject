"""Internal temporary workspace aliases must not prevent offline OCR execution."""

from contextlib import contextmanager
from pathlib import Path

import pytest
from genealogy_ocr import adapters, metric, rapid
from genealogy_ocr.api import OCRService
from genealogy_ocr.contracts import Profile
from genealogy_ocr.local import safe_path
from test_ocr_package import page as page


@pytest.mark.parametrize("engine", ["metric-htr", "rapidocr"])
def test_internal_temporary_workspace_is_canonical(engine, page, tmp_path, monkeypatch):
    page.document_type = "metric_book" if engine == "metric-htr" else "newspaper"
    weights = tmp_path / "weights"
    weights.mkdir()
    names = metric.WEIGHT_FILES if engine == "metric-htr" else (rapid.DETECTOR, rapid.RECOGNIZER)
    for name in names:
        (weights / name).write_bytes(b"synthetic fixture, no model inference")
    original_temporary_directory = adapters.tempfile.TemporaryDirectory

    @contextmanager
    def aliased_temporary_directory(**kwargs):
        with original_temporary_directory(dir=tmp_path, **kwargs) as name:
            path = Path(name)
            # Model a host-provided alias without requiring Windows 8.3 names or symlink rights.
            alias = path / ".." / path.name
            assert alias.resolve() == path.resolve()
            assert alias.absolute() != alias.resolve()
            yield str(alias)

    calls = []

    def backend(config, image, model_root, work):
        calls.append(work)
        assert work == work.resolve()
        assert image.parent == work and image.is_file()
        assert model_root == weights
        return {
            "text": "Текстъ ѣ",
            "fragments": [{"text": "Текстъ ѣ", "bbox": [0, 0, 5, 3]}],
            "device": "cpu",
        }

    monkeypatch.setattr(adapters.tempfile, "TemporaryDirectory", aliased_temporary_directory)
    monkeypatch.setattr(adapters, "python_backend", backend)
    profile = Profile(adapter={"engine": engine, "weights": "weights"})
    outcome = OCRService(tmp_path, tmp_path, {page.model: profile}).recognize_page(page)
    assert outcome.status == "completed", outcome.attempts[-1].result.errors
    assert outcome.to_ocr_page_result().recognized_text == "Текстъ ѣ"
    assert len(calls) == 1
    assert not calls[0].exists()


def test_untrusted_storage_root_alias_is_still_rejected(tmp_path):
    nested = tmp_path / "nested"
    nested.mkdir()
    with pytest.raises(ValueError, match="linked root"):
        safe_path(nested / "..", "input.png")
    with pytest.raises(ValueError, match="Unsafe relative path"):
        safe_path(tmp_path, "../input.png")
