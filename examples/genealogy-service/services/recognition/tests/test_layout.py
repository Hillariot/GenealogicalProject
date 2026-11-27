"""Small raster fixtures and a stubbed line recognizer; no model files are needed."""

import io

import pytest
from genealogy_ocr import adapters
from genealogy_ocr.api import OCRService, PageOutcome, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import digest_file
from genealogy_ocr.layout import detect_layout
from genealogy_ocr.local import LocalStorage
from PIL import Image, ImageDraw


def draw_line(draw, x, y, width, height=6):
    for left in range(x, x + width, 5):
        draw.rectangle((left, y, min(left + 2, x + width - 1), y + height - 1), fill=12)


@pytest.fixture
def single_column():
    image = Image.new("L", (230, 120), 230)
    draw = ImageDraw.Draw(image)
    for y, width in [(18, 128), (43, 115), (73, 93)]:
        draw_line(draw, 13, y, width)
    return image


@pytest.fixture
def newspaper():
    image = Image.new("L", (300, 140), 240)
    draw = ImageDraw.Draw(image)
    draw_line(draw, 10, 8, 272)
    for index in range(5):
        draw_line(draw, 20, 26 + 18 * index, 80 - index)
        draw_line(draw, 170, 28 + 18 * index, 109 - index)
    return image


@pytest.fixture
def ledger():
    image = Image.new("L", (260, 155), 248)
    draw = ImageDraw.Draw(image)
    for y in (39, 80, 122):
        draw.line((20, y, 234, y), fill=25, width=2)
    for x in (20, 91, 154, 234):
        draw.line((x, 39, x, 123), fill=25, width=2)
    for x, y, width in [
        (30, 14, 135),
        (26, 53, 42),
        (95, 52, 34),
        (161, 58, 56),
        (29, 94, 29),
        (158, 90, 43),
        (163, 105, 57),
        (32, 140, 110),
    ]:
        draw_line(draw, x, y, width)
    return image


def test_single_column_coordinates_and_crops_at_original_scale(single_column):
    image = single_column.resize((1840, 960), Image.Resampling.NEAREST)
    layout = detect_layout(image, "metric_book")
    assert layout.status == "ready"
    assert len(layout.areas) == 1
    for (box, crop), y in zip(layout.crops(image), (18, 43, 73), strict=True):
        left, top, right, bottom = box
        assert abs(left - 13 * 8) <= 2
        assert abs(top - y * 8) <= 2
        assert abs(bottom - (y + 6) * 8) <= 2
        assert crop.size == (right - left, bottom - top)
        assert crop.getextrema()[0] == 12


def test_columns_follow_heading_and_remain_column_major(newspaper):
    layout = detect_layout(newspaper, "newspaper")
    assert layout.status == "ready"
    heading, left, right = layout.areas
    assert [area.kind for area in layout.areas] == ["heading", "column", "column"]
    assert len(heading.lines) == 1 and heading.bbox[1] == 8
    assert max(box[2] for box in left.lines) < min(box[0] for box in right.lines)
    assert [box[1] for box, _ in layout.crops(newspaper)] == [
        8,
        26,
        44,
        62,
        80,
        98,
        28,
        46,
        64,
        82,
        100,
    ]


@pytest.mark.parametrize("kind", ["metric_book", "revision_list"])
def test_table_cells_follow_rows_and_keep_multiple_lines(ledger, kind):
    layout = detect_layout(ledger, kind)
    assert layout.status == "ready"
    heading, *cells, footer = layout.areas
    assert heading.kind == footer.kind == "block"
    assert [area.kind for area in cells] == ["cell"] * 5
    assert [(area.lines[0][0], area.lines[0][1]) for area in cells] == [
        (26, 53),
        (95, 52),
        (161, 58),
        (29, 94),
        (158, 90),
    ]
    assert [box[1] for box in cells[-1].lines] == [90, 105]
    assert all(
        area.bbox[0] < box[0] < box[2] < area.bbox[2]
        and area.bbox[1] < box[1] < box[3] < area.bbox[3]
        for area in cells
        for box in area.lines
    )


def test_unruled_revision_rows_read_across_before_moving_down(newspaper):
    layout = detect_layout(newspaper, "revision_list")
    assert layout.status == "ready"
    assert [area.kind for area in layout.areas] == ["row"] * 6
    assert [box[1] for area in layout.areas for box in area.lines] == [
        8,
        26,
        28,
        44,
        46,
        62,
        64,
        80,
        82,
        98,
        100,
    ]


def test_empty_and_unresolved_columns_produce_no_crops(newspaper):
    blank = Image.new("L", newspaper.size, 240)
    layout = detect_layout(blank, "newspaper")
    assert layout.status == "empty" and not list(layout.crops(blank))
    uncertain = newspaper.crop((0, 20, 300, 60))
    layout = detect_layout(uncertain, "newspaper")
    assert layout.status == "ambiguous" and not list(layout.crops(uncertain))


def request_for(store, image):
    png = io.BytesIO()
    image.save(png, "PNG")
    store.write_bytes("page.png", png.getvalue())
    path = store.path("page.png")
    return PageRequest(
        processing_id="layout-test",
        source_ids=dict(source_id="archive", document_id="document", page_id="page"),
        image_id="scan",
        image=dict(
            path="page.png", sha256=digest_file(path), width=image.width, height=image.height
        ),
        document_type="metric_book",
        page_number=1,
        source=dict(description="Synthetic layout fixture"),
        model="lines",
    )


def test_ocr_service_sends_only_line_crops_and_keeps_page_mode(
    tmp_path, monkeypatch, single_column
):
    store = LocalStorage(tmp_path.resolve())
    request = request_for(store, single_column)
    catalog = {
        "lines": Profile.model_validate(
            {
                "adapter": {
                    "engine": "trocr-ru",
                    "weights": "test",
                    "input_scope": "line",
                }
            }
        ),
        "page": Profile.model_validate({"adapter": {"engine": "rapidocr", "weights": "test"}}),
    }
    monkeypatch.setattr(adapters, "weight_inventory", lambda config, root: (root, {}))
    received = []

    def recognize(config, image, weights, work):
        with Image.open(image) as crop:
            received.append((config.input_scope, crop.size))
        return {"text": f"Строка {len(received)}", "fragments": [], "device": "cpu"}

    monkeypatch.setattr(adapters, "python_backend", recognize)
    service = OCRService(store.root, store.root, catalog, segment_lines=True)
    result = service.recognize_page(request)
    result = PageOutcome.model_validate_json(result.model_dump_json())
    boxes = [box for box, _ in detect_layout(single_column, "metric_book").crops(single_column)]
    assert received == [("line", (b[2] - b[0], b[3] - b[1])) for b in boxes]
    assert result.status == "completed"
    assert result.attempts[0].result.configuration["line_segmentation"]["status"] == "ready"
    projected = result.to_ocr_page_result()
    assert [fragment.bbox for fragment in projected.fragments] == boxes
    assert [fragment.kind for fragment in projected.fragments] == ["line"] * 3
    assert projected.recognized_text == "Строка 1\nСтрока 2\nСтрока 3"

    outcome = service.recognize_page(request.model_copy(update={"model": "page"}))
    assert outcome.status == "completed"
    assert received[-1] == ("page", single_column.size)
    default = OCRService(store.root, store.root, catalog).recognize_page(request)
    assert default.status == "completed" and received[-1] == ("line", single_column.size)

    blank = Image.new("L", single_column.size, 240)
    blank_request = request_for(store, blank)
    count = len(received)
    rejected = service.recognize_page(blank_request)
    assert rejected.status == "failed" and len(received) == count
    assert rejected.attempts[0].result.errors[0].code == "LayoutUnavailable"
    assert rejected.attempts[0].result.configuration["line_segmentation"]["status"] == "empty"
    fallback = service.recognize_page(
        blank_request.model_copy(update={"fallback_model": "page", "allow_fallback": True})
    )
    assert fallback.status == "completed" and len(fallback.attempts) == 2
    assert received[count:] == [("page", blank.size)]
