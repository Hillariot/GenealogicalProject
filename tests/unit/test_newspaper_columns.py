"""Column recognition through the public page interface with offline backend fixtures."""

import math
from pathlib import Path
from types import SimpleNamespace

import pytest
from genealogy_ocr import adapters
from genealogy_ocr.api import OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import digest_file
from genealogy_ocr.newspaper import restore_geometry
from genealogy_ocr.newspaper_columns import Line, reading_groups
from genealogy_ocr.result import OCRPageResult
from PIL import Image, ImageDraw


def native_payload(engine, rows):
    fragments, layout = [], []
    for text, (x0, y0, x1, y1) in rows:
        if engine == "rapidocr":
            fragments.append(
                {
                    "text": text,
                    "polygon": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                    "confidence": 0.96,
                }
            )
        else:
            layout.append({"kind": "line", "text": text, "bbox": [x0, y0, x1, y1]})
            middle = (x0 + x1) // 2
            for word, (left, right) in zip(text.split(), [(x0, middle), (middle, x1)], strict=True):
                fragments.append({"bbox": [left, y0, right, y1], "text": word, "confidence": 96})
    return {
        "text": "\n".join(text for text, _ in rows) + "\n",
        "text_layout": layout,
        "fragments": fragments,
        "device": "cpu",
        "engine_version": "fixture",
    }


@pytest.mark.parametrize("engine", ["tesseract", "rapidocr"])
@pytest.mark.parametrize(
    "multicolumn, drop_from_crop", [(False, False), (True, False), (True, True)]
)
def test_columns_keep_text_heading_and_original_coordinates(
    tmp_path, monkeypatch, engine, drop_from_crop, multicolumn
):
    _check_columns(tmp_path, monkeypatch, engine, drop_from_crop, multicolumn)


def _check_columns(tmp_path, monkeypatch, engine, drop_from_crop, multicolumn):
    heading = [("ОБЩИЙ ЗАГОЛОВОК", (24, 15, 274, 34))]
    left = [(f"левая строка-{i}", (20, 53 + 19 * i, 133, 66 + 19 * i)) for i in range(5)]
    right = [(f"правая строка-{i}", (168, 54 + 19 * i, 287, 67 + 19 * i)) for i in range(5)]
    native_order = heading + (
        [row for pair in zip(left, right, strict=True) for row in pair] if multicolumn else left
    )
    original = Image.new("RGB", (310, 175), "white")
    draw = ImageDraw.Draw(original)
    for index, (_, (x0, y0, x1, y1)) in enumerate(native_order, 1):
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=(index, 0, 0))
    path = tmp_path / "newspaper.png"
    original.save(path)
    monkeypatch.setattr(adapters, "weight_inventory", lambda config, root: (root, {}))
    calls = []

    def engine_call(config, image_path: Path, _weights, _work):
        rows = []
        with Image.open(image_path) as image:
            for index, (text, _) in enumerate(native_order, 1):
                # Each marked line has a unique solid color, allowing the fixture
                # to return boxes measured in the exact image passed to the backend.
                mask = image.getchannel("R").point([255 if i == index else 0 for i in range(256)])
                if box := mask.getbbox():
                    rows.append((text, box))
            calls.append((image.size, config.psm, config.timeout_seconds))
        if image.size != original.size and drop_from_crop and rows[0][0].startswith("левая"):
            rows.pop()
        return native_payload(engine, rows)

    monkeypatch.setattr(
        adapters, "tesseract" if engine == "tesseract" else "python_backend", engine_call
    )
    request = PageRequest(
        processing_id="newspaper-check",
        source_ids={"source_id": "source", "document_id": "doc", "page_id": "page"},
        image_id="scan",
        image={
            "path": path.name,
            "width": original.width,
            "height": original.height,
            "sha256": digest_file(path),
        },
        document_type="newspaper",
        page_number=1,
        model="print",
        source={"description": "Column regression fixture"},
    )

    def run():
        profile = Profile(adapter={"engine": engine, "weights": engine})
        return OCRService(tmp_path, tmp_path, {"print": profile}).recognize_page(request)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "recognize_columns", lambda payload, *_: payload)
        baseline = run()
    native = baseline.to_ocr_page_result()
    assert native.recognized_text.splitlines() == [text for text, _ in native_order]
    assert len(calls) == 1
    outcome = run()
    result = outcome.to_ocr_page_result()
    assert result.status == "completed"
    if not multicolumn:
        assert len(calls) == 2
        assert result == native
        return
    assert len(calls) == 5  # Baseline page, layout page, title and two column crops.
    assert all(size != original.size and 0 < timeout <= 120 for size, _, timeout in calls[2:])
    if engine == "tesseract":
        assert all(psm == 4 for _, psm, _ in calls[2:])
    expected = heading + left + right
    assert [line for line in result.recognized_text.splitlines() if line] == [
        text for text, _ in expected
    ]
    lines = [fragment for fragment in result.fragments if fragment.kind == "line"]
    assert [(line.text, tuple(line.bbox)) for line in lines] == expected
    assert [line.order for line in lines] == list(range(len(expected)))
    assert lines[0].role == "heading_candidate"
    assert all(line.role is None for line in lines[1:])
    blocks = [fragment for fragment in result.fragments if fragment.kind == "block"]
    assert [line.parent_id for line in lines] == [blocks[0].fragment_id] + [
        blocks[1].fragment_id
    ] * 5 + [blocks[2].fragment_id] * 5
    if engine == "tesseract":
        words = [fragment for fragment in result.fragments if fragment.kind == "word"]
        assert [word.text for word in words] == [
            word for text, _ in expected for word in text.split()
        ]
        assert [word.parent_id for word in words] == [
            line.fragment_id for line in lines for _ in range(2)
        ]
    assert len({fragment.fragment_id for fragment in result.fragments}) == len(result.fragments)
    assert result.image_sha256 == digest_file(path)
    assert OCRPageResult.model_validate_json(result.model_dump_json()) == result
    areas = outcome.attempts[-1].result.configuration["newspaper_areas"]
    assert [area["source"] for area in areas] == [
        "crop",
        "page" if drop_from_crop else "crop",
        "crop",
    ]


def test_column_crop_deadline_never_exceeds_configured_timeout(tmp_path, monkeypatch):
    # A monotonic clock can return the same tick for the page and crop.
    # IEEE 754 addition/subtraction at an exponent boundary can round above
    # the configured duration by one ULP even when no time has elapsed.
    tick = math.nextafter(128.0, 0.0)
    assert tick + 120 - tick > 120
    monkeypatch.setattr(
        adapters,
        "time",
        SimpleNamespace(monotonic=lambda: tick, perf_counter=adapters.time.perf_counter),
    )
    _check_columns(tmp_path, monkeypatch, "tesseract", True, True)


def test_partial_width_heading_and_full_width_middle_heading():
    def line(label, x0, y0, x1):
        return Line((x0, y0, x1, y0 + 12), label, [])

    headline = line("title", 15, 10, 198)
    left = [line(f"left {i}", 10, 32 + i * 19, 83) for i in range(7)]
    center = [line(f"center {i}", 118, 32 + i * 19, 197) for i in range(7)]
    right = [line(f"right {i}", 228, 32 + i * 19, 309) for i in range(7)]
    groups = reading_groups([headline, *right, *center, *left], 12)
    assert groups == [([headline], True), (left, False), (center, False), (right, False)]

    divider = line("middle title", 12, 89, 309)
    below = [
        Line((x0, y0 + 100, x1, y1 + 100), line.text, [])
        for line in left + right
        for x0, y0, x1, y1 in [line.box]
    ]
    groups = reading_groups(left[:3] + right[:3] + [divider] + below, 12)
    assert groups == [
        (left[:3], False),
        (right[:3], False),
        ([divider], True),
        (below[:7], False),
        (below[7:], False),
    ]


def test_rapidocr_polygon_is_restored_from_deskewed_coordinates():
    payload = {"fragments": [{"polygon": [[15, 30], [45, 30], [45, 40], [15, 40]]}]}
    restore_geometry(payload, (1, 0, -5, 0, 1, -10), 100, 100)
    assert payload["fragments"][0]["bbox"] == [10, 20, 40, 30]
    assert payload["fragments"][0]["polygon"] == [[10, 20], [40, 20], [40, 30], [10, 30]]
