"""Prepare ordered line crops on a bounded CPU raster; retain original pixel coordinates."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import accumulate, pairwise
from statistics import median
from typing import Literal

from PIL import Image

from genealogy_ocr.data import Box, Category
from genealogy_ocr.newspaper_columns import Line, envelope, reading_groups

ANALYSIS_EDGE = 1600
MAX_LINES = 500
MAX_CELLS = 512


@dataclass(frozen=True)
class TextArea:
    kind: Literal["block", "column", "heading", "cell", "row"]
    bbox: Box
    lines: tuple[Box, ...]


@dataclass(frozen=True)
class PageLayout:
    status: Literal["ready", "empty", "ambiguous"]
    image_size: tuple[int, int]
    areas: tuple[TextArea, ...] = ()
    reason: str | None = None

    def crops(self, image: Image.Image) -> Iterator[tuple[Box, Image.Image]]:
        """Yield independent, unscaled line rasters in reading order."""
        if image.size != self.image_size:
            raise ValueError("Line crops require the original image dimensions")
        for area in self.areas:
            for box in area.lines:
                yield box, image.crop(box)

    def metadata(self) -> dict:
        return {
            "status": self.status,
            "reason": self.reason,
            "image_size": list(self.image_size),
            "areas": [
                {
                    "kind": area.kind,
                    "bbox": list(area.bbox),
                    "lines": [list(box) for box in area.lines],
                }
                for area in self.areas
            ],
        }


class LayoutUnavailable(RuntimeError):
    """A line-only recognizer cannot safely use this page."""


def spans(indices, *, gap=0):
    """Group consecutive indices as half-open intervals."""
    runs = []
    for index in indices:
        if runs and index <= runs[-1][1] + gap:
            runs[-1] = runs[-1][0], index + 1
        else:
            runs.append((index, index + 1))
    return runs


def row_ink(mask):
    data = mask.tobytes()
    return [
        data[offset : offset + mask.width].count(255) for offset in range(0, len(data), mask.width)
    ]


def bands(mask):
    return spans((i for i, count in enumerate(row_ink(mask)) if count >= 2), gap=1)


def line_boxes(mask, bounds: Box, *, split: bool) -> tuple[list[Box], bool]:
    x0, y0, x1, y1 = bounds
    if x0 >= x1 or y0 >= y1:
        return [], False
    selection = mask.crop(bounds)
    rows = bands(selection)
    if not rows:
        return [], False
    # A larger gap than ordinary character/word spacing can separate columns or cells.
    wide_gap = max(8, min(64, round(2 * median(bottom - top for top, bottom in rows))))
    found, split_seen = [], False
    for top, bottom in rows:
        band = selection.crop((0, top, selection.width, bottom))
        columns = (
            spans(
                (i for i, occupied in enumerate(band.getprojection()[0]) if occupied), gap=wide_gap
            )
            if split
            else [(0, selection.width)]
        )
        split_seen |= len(columns) > 1
        for left, right in columns:
            section = band.crop((left, 0, right, band.height))
            # Resolve vertically staggered lines after separating their horizontal ranges.
            for start, end in bands(section):
                row = section.crop((0, start, section.width, end))
                if (tight := row.getbbox()) is None:
                    continue
                a, b, c, d = tight
                if row.width >= 16 and row.height >= 12:
                    ink = sum(row_ink(row))
                    if ink * 5 > 4 * (c - a) * (d - b):
                        raise LayoutUnavailable(
                            "Dense image region cannot be isolated as text lines"
                        )
                found.append(
                    (x0 + left + a, y0 + top + start + b, x0 + left + c, y0 + top + start + d)
                )
                if len(found) > MAX_LINES:
                    raise LayoutUnavailable("Too many line candidates")
    return found, split_seen


def rule_spans(mask, extent):
    # Count continuous ink strokes. Repeated glyphs often align across several rows,
    # but the whitespace between them is evidence against a table rule.
    stroke = bytes([255]) * max(1, (55 * extent + 99) // 100)
    data = mask.tobytes()
    return spans(
        offset // mask.width
        for offset in range(0, len(data), mask.width)
        if stroke in data[offset : offset + mask.width]
    )


def ruled_grid(mask, ink: Box):
    left, top, right, bottom = ink
    horizontal = rule_spans(mask, right - left)
    vertical = rule_spans(mask.transpose(Image.Transpose.TRANSPOSE), bottom - top)
    if len(horizontal) < 2 or len(vertical) < 2:
        return None
    if (len(horizontal) - 1) * (len(vertical) - 1) > MAX_CELLS:
        raise LayoutUnavailable("Too many potential table cells")
    crossings = [
        mask.getpixel(((x0 + x1 - 1) // 2, (y0 + y1 - 1) // 2))
        for y0, y1 in horizontal
        for x0, x1 in vertical
    ]
    if crossings.count(255) * 4 < len(crossings) * 3:
        return None
    return horizontal, vertical


def area_for(lines, kind="block"):
    seeds = sorted(
        (Line(box, "", []) for box in lines), key=lambda item: (item.center_y, item.box[0])
    )
    if seeds:
        return TextArea(kind, envelope(seeds), tuple(line.box for line in seeds))
    return None


def archival_rows(boxes: list[Box]) -> list[TextArea]:
    lines = sorted((Line(box, "", []) for box in boxes), key=lambda line: line.center_y)
    tolerance = median(line.box[3] - line.box[1] for line in lines) / 2
    rows: list[list[Line]] = []
    for line in lines:
        if not rows or line.center_y - rows[-1][0].center_y > tolerance:
            rows.append([])
        rows[-1].append(line)
    for row in rows:
        row.sort(key=lambda line: line.box[0])
        if any(left.box[2] > right.box[0] for left, right in pairwise(row)):
            raise LayoutUnavailable("Unruled rows have overlapping text areas")
    return [TextArea("row", envelope(row), tuple(line.box for line in row)) for row in rows]


def table_areas(mask, grid):
    horizontal, vertical = grid
    top, bottom = horizontal[0][0], horizontal[-1][1]
    left, right = vertical[0][0], vertical[-1][1]
    for side in ((0, top, left, bottom), (right, top, mask.width, bottom)):
        if line_boxes(mask, side, split=False)[0]:
            raise LayoutUnavailable("Text beside the table has uncertain reading order")
    areas = []
    before, _ = line_boxes(mask, (0, 0, mask.width, top), split=False)
    if section := area_for(before):
        areas.append(section)
    for (_, y0), (y1, _) in pairwise(horizontal):
        for (_, x0), (x1, _) in pairwise(vertical):
            bounds = x0, y0, x1, y1
            lines, _ = line_boxes(mask, bounds, split=False)
            if section := area_for(lines, "cell"):
                areas.append(TextArea("cell", bounds, section.lines))
    after, _ = line_boxes(mask, (0, bottom, mask.width, mask.height), split=False)
    if section := area_for(after):
        areas.append(section)
    return areas


def detect_layout(image: Image.Image, category: Category) -> PageLayout:
    """Analyze newspaper columns or ruled archival tables and prepare original-pixel lines."""
    scale = min(1, ANALYSIS_EDGE / max(image.size))
    raster = (
        image.resize(
            tuple(max(1, round(side * scale)) for side in image.size), Image.Resampling.BOX
        )
        if scale < 1
        else image
    )
    gray = raster.convert("L")
    middle = raster.width * raster.height // 2
    background = next(
        value for value, count in enumerate(accumulate(gray.histogram())) if count > middle
    )
    mask = gray.point([255 if value <= background - 30 else 0 for value in range(256)])
    ink = mask.getbbox()
    if ink is None:
        return PageLayout("empty", image.size, reason="No separated foreground ink")
    if background < 80:
        return PageLayout("ambiguous", image.size, reason="Dark background prevents line isolation")

    try:
        grid = ruled_grid(mask, ink) if category != "newspaper" else None
        if grid is not None:
            areas = table_areas(mask, grid)
        else:
            boxes, splits = line_boxes(mask, ink, split=True)
            areas = []
            if category == "newspaper" and boxes:
                lines = [Line(box, "", []) for box in boxes]
                height = median(y1 - y0 for _, y0, _, y1 in boxes)
                groups = reading_groups(lines, height)
                if splits and len(groups) == 1:
                    raise LayoutUnavailable("Wide gaps do not form reliable newspaper columns")
                areas = [
                    TextArea(
                        "heading" if spanning else "column" if len(groups) > 1 else "block",
                        envelope(group),
                        tuple(line.box for line in group),
                    )
                    for group, spanning in groups
                ]
            elif boxes and splits:
                areas = archival_rows(boxes)
            elif section := area_for(boxes):
                areas = [section]
        count = sum(len(area.lines) for area in areas)
        if count > MAX_LINES:
            raise LayoutUnavailable("Too many line candidates")
        heights = [y1 - y0 for area in areas for _, y0, _, y1 in area.lines]
        if len(heights) >= 3 and max(heights) > 3 * median(heights):
            raise LayoutUnavailable("Overlapping rows cannot be separated reliably")
    except LayoutUnavailable as exc:
        return PageLayout("ambiguous", image.size, reason=str(exc))

    if not areas:
        return PageLayout("empty", image.size, reason="No usable text lines")
    width, height = image.size
    w, h = raster.size

    def original(box):
        x0, y0, x1, y1 = box
        return x0 * width // w, y0 * height // h, -(-x1 * width // w), -(-y1 * height // h)

    return PageLayout(
        "ready",
        image.size,
        tuple(
            TextArea(area.kind, original(area.bbox), tuple(original(box) for box in area.lines))
            for area in areas
        ),
    )


def recognize_lines(
    layout: PageLayout,
    raster: Image.Image,
    recognize: Callable[[Image.Image], dict],
    device: str,
) -> dict:
    """Send each crop to a line adapter and publish geometry on the source raster."""
    fragments, errors, metadata = [], [], {}
    for order, (box, crop) in enumerate(layout.crops(raster)):
        with crop:
            response = recognize(crop)
        text = response.get("text")
        if not isinstance(text, str) or response.get("device") != device:
            raise ValueError("Malformed line OCR output or unexpected device")
        if order == 0:
            metadata = {
                k: v
                for k, v in response.items()
                if k not in {"text", "fragments", "errors", "text_layout"}
            }
        line_errors = response.get("errors") or []
        if not text.strip() and not line_errors:
            line_errors = [
                {"code": "empty_line_ocr", "message": "The cropped line returned no text"}
            ]
        errors.extend(dict(error, region_id=f"fragment-{order:06d}") for error in line_errors)
        fragments.append({"text": text, "bbox": list(box)})
    if not any(fragment["text"].strip() for fragment in fragments):
        raise RuntimeError("None of the segmented lines produced text")
    return {
        **metadata,
        "text": "\n".join(fragment["text"] for fragment in fragments),
        "fragments": fragments,
        "errors": errors,
        "order_policy": "Reading order of the detected lines on the original page",
    }
