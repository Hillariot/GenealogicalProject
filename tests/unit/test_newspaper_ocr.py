"""Newspaper OCR transport, layout and opt-in native integration."""

import os
import subprocess
from pathlib import Path

import pytest
from genealogy_ocr import adapters
from genealogy_ocr.api import OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import digest_file
from genealogy_ocr.newspaper import NewspaperSettings, prepare_raster, restore_geometry
from genealogy_ocr.result import OCRPageResult
from PIL import Image, ImageOps

from devbridge.storage import LocalStorage

ROOT = Path(__file__).resolve().parents[2]
SCANS = ROOT / "tests/ocr_benchmark/images"


def test_newspaper_hocr_links_heading_and_retains_native_order(tmp_path, monkeypatch):
    executable = tmp_path / "tesseract.exe"
    executable.touch()
    monkeypatch.setattr(adapters.shutil, "which", lambda value: str(executable))

    def execute(args, **kwargs):
        if "--version" in args:
            return subprocess.CompletedProcess(args, 0, "tesseract test\n", "")
        assert args[args.index("-l") + 1] == "orus"
        assert "tessedit_create_hocr=1" in args
        storage = LocalStorage(tmp_path)
        storage.write_text("tesseract.txt", "Вѣсти\n\nМіръ\n")
        storage.write_text(
            "tesseract.tsv",
            "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "3\t1\t1\t0\t0\t1\t20\t30\t10\t-1\t\n"
            "4\t1\t1\t1\t1\t1\t20\t25\t5\t-1\t\n"
            "5\t1\t1\t1\t1\t1\t20\t25\t5\t98\tВѣсти\n"
            "3\t1\t2\t0\t0\t41\t2\t25\t10\t-1\t\n"
            "4\t1\t2\t1\t1\t41\t2\t25\t5\t-1\t\n"
            "5\t1\t2\t1\t1\t41\t2\t25\t5\t96\tМіръ\n",
        )
        storage.write_text(
            "tesseract.hocr",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            '<span class="ocr_header" title="bbox 1 20 26 25; baseline 0 0">Вѣсти</span>'
            "</body></html>",
        )
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(adapters.subprocess, "run", execute)
    config = adapters.EngineConfig(
        engine="tesseract", weights="iskra", newspaper={"language": "orus"}
    )
    payload = adapters.tesseract(config, tmp_path / "input.png", tmp_path, tmp_path)
    assert payload["text"] == "Вѣсти\n\nМіръ\n"
    blocks = [item for item in payload["text_layout"] if item["kind"] == "block"]
    lines = [item for item in payload["text_layout"] if item["kind"] == "line"]
    assert [block["text"] for block in blocks] == ["Вѣсти", "Міръ"]
    assert [line["parent_id"] for line in lines] == [block["fragment_id"] for block in blocks]
    assert [word["parent_id"] for word in payload["fragments"]] == [
        line["fragment_id"] for line in lines
    ]
    assert lines[0]["role"] == "heading" and lines[1]["role"] is None


def test_affine_geometry_is_restored_to_source_pixels():
    source = Image.new("RGB", (80, 30), "white")
    corrected, inverse = prepare_raster(source, NewspaperSettings(deskew_degrees=10))
    assert corrected.width > source.width and corrected.height > source.height
    x, y = corrected.width // 2, corrected.height // 2
    payload = {"fragments": [{"bbox": [x - 3, y - 3, x + 3, y + 3]}]}
    restore_geometry(payload, inverse, *source.size)
    left, top, right, bottom = payload["fragments"][0]["bbox"]
    assert left < 40 < right and top < 15 < bottom
    payload = {"fragments": [{"bbox": [-10, -10, -5, -5]}]}
    restore_geometry(payload, (1, 0, 0, 0, 1, 0), *source.size)
    assert payload["fragments"][0]["bbox"] is None


def recognize(image_root, image, profile, weights, executable, **settings):
    with Image.open(image) as raster:
        width, height = raster.size
    request = PageRequest(
        processing_id="newspaper-check",
        source_ids={
            "source_id": "newspaper-source",
            "document_id": "newspaper-doc",
            "page_id": "page-1",
        },
        image_id="newspaper-image",
        image={
            "path": image.relative_to(image_root).as_posix(),
            "width": width,
            "height": height,
            "sha256": digest_file(image),
        },
        document_type="newspaper",
        page_number=1,
        model="newspaper",
        source={"description": "Existing or derived newspaper test image"},
    )
    profile_config = Profile(
        adapter={
            "engine": "tesseract",
            "executable": executable,
            "weights": profile,
            "newspaper": settings,
        }
    )
    outcome = OCRService(image_root, weights, {"newspaper": profile_config}).recognize_page(request)
    assert outcome.status == "completed", outcome.attempts[-1].result.errors
    result = outcome.to_ocr_page_result(
        image_ref="/api/v1/documents/newspaper-doc/pages/page-1/image"
    )
    assert OCRPageResult.model_validate_json(result.model_dump_json()) == result
    assert result.image_sha256 == digest_file(image)
    assert result.recognized_text == outcome.attempts[-1].result.recognized_text
    return result


def test_real_single_multicolumn_and_degraded_newspaper(tmp_path):
    weights = os.getenv("GENEALOGY_OCR_CPU_WEIGHTS")
    executable = os.getenv("GENEALOGY_OCR_TESSERACT")
    if not weights or not executable:
        pytest.skip("Set local Tesseract executable and CPU weights")
    first, second = (SCANS / f"newspaper_0{i}.jpg" for i in (1, 2))
    single = recognize(SCANS, first, "tesseract", Path(weights), executable)
    assert "Кашаевскому" in single.recognized_text
    assert any(
        "Кашаевскому" in f.text and f.role in {"heading", "heading_candidate"}
        for f in single.fragments
    )
    assert any(
        "Хромова" in fragment.text for fragment in single.fragments if fragment.kind == "line"
    )
    assert single.page_id == "page-1" and single.image_ref.endswith("/page-1/image")

    columns = []
    for scan in (first, second):
        with Image.open(scan) as image:
            columns.append(
                ImageOps.autocontrast(image.convert("L")).point(lambda x: 255 if x > 110 else 0)
            )
    left, right = columns
    split = left.width + 80
    canvas = Image.new(
        "L", (left.width + right.width + 160, max(left.height, right.height) + 40), 255
    )
    canvas.paste(left, (15, 15))
    canvas.paste(right, (left.width + 145, 15))
    for angle in (0, 5):
        raster = canvas.convert("RGB")
        if angle:
            raster, _ = prepare_raster(raster, NewspaperSettings(deskew_degrees=-angle))
            raster = raster.point(lambda x: round(110 + 0.43 * x))
        source = tmp_path / f"columns-{angle}.png"
        raster.save(source)
        result = recognize(
            tmp_path,
            source,
            "tesseract",
            Path(weights),
            executable,
            deskew_degrees=angle,
            enhance_contrast=bool(angle),
        )
        assert result.recognized_text.index("Хромова") < result.recognized_text.index("Ерочкина")
        blocks = [fragment for fragment in result.fragments if fragment.kind == "block"]
        by_id = {
            fragment.fragment_id: fragment for fragment in result.fragments if fragment.fragment_id
        }
        lines = [fragment for fragment in result.fragments if fragment.kind == "line"]
        assert all(by_id[line.parent_id].kind == "block" for line in lines)
        assert all(0 <= b.bbox[0] < b.bbox[2] <= raster.width for b in blocks if b.bbox)
        left_block = next(b for b in blocks if "Хромова" in b.text)
        right_block = next(b for b in blocks if "Ерочкина" in b.text)
        assert left_block.order < right_block.order
        if not angle:
            assert left_block.bbox[2] < split < right_block.bbox[0]


def test_real_prereform_example():
    source = os.getenv("GENEALOGY_OCR_ISKRA_EXAMPLE")
    weights = os.getenv("GENEALOGY_OCR_ISKRA_WEIGHTS")
    executable = os.getenv("GENEALOGY_OCR_TESSERACT")
    if not source or not weights or not executable:
        pytest.skip("Set local Iskra weights and published example path")
    image = Path(source).resolve()
    result = recognize(image.parent, image, "iskra", Path(weights), executable, language="orus")
    assert result.model_id == "tesseract/orus"
    assert any(letter in result.recognized_text for letter in "ѣѢіІ")
