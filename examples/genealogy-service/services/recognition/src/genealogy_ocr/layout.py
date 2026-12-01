"""Prepare ordered line crops on a bounded CPU raster; retain original pixel coordinates."""

from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from itertools import accumulate, pairwise
from statistics import median
from typing import Literal

from PIL import Image, ImageChops, ImageFilter
from pydantic import Field

from genealogy_ocr.data import Box, Category
from genealogy_ocr.local import Model
from genealogy_ocr.newspaper import NewspaperSettings, prepare_raster
from genealogy_ocr.newspaper_columns import Line, envelope, reading_groups

ANALYSIS_EDGE = 1600
MAX_LINES = 500
MAX_CELLS = 512


class LayoutSettings(Model):
    """Optional preparation; source pixels and diplomatic text remain immutable."""

    adaptive_threshold: bool = False
    enhance_contrast: bool = False
    auto_deskew: bool = False
    max_skew_degrees: float = Field(default=3, gt=0, le=5, allow_inf_nan=False)
    threshold_delta: int = Field(default=30, ge=3, le=80, strict=True)
    rule_gap: int = Field(default=2, ge=0, le=5, strict=True)


def analysis_mask(image, settings):
    gray = image.convert("L")
    middle = gray.width * gray.height // 2
    background = next(
        value for value, count in enumerate(accumulate(gray.histogram())) if count > middle
    )
    if settings.adaptive_threshold:
        # Illumination correction is only for structure; never binarize OCR input.
        local = gray.filter(ImageFilter.BoxBlur(15))
        difference = ImageChops.subtract(local, gray)
        mask = difference.point(
            [255 if value >= max(3, settings.threshold_delta // 3) else 0 for value in range(256)]
        )
    else:
        mask = gray.point(
            [255 if value <= background - settings.threshold_delta else 0 for value in range(256)]
        )
    return mask, background


def prepare_layout_raster(image, settings):
    """Reuse expanded-canvas affine preparation; return output-to-input mapping."""
    angle = 0.0
    if settings.auto_deskew:
        small = image.copy()
        small.thumbnail((600, 600), Image.Resampling.BOX)
        mask, _ = analysis_mask(small, settings)

        def score(candidate):
            return sum(value * value for value in row_ink(candidate))

        baseline = score(mask)
        candidates = [(baseline, 0.0)]
        steps = round(settings.max_skew_degrees * 4)
        for step in range(-steps, steps + 1):
            trial = step / 4
            rotated = mask.rotate(
                trial, resample=Image.Resampling.NEAREST, expand=True, fillcolor=0
            )
            candidates.append((score(rotated), trial))
        best, proposed = max(candidates, key=lambda pair: (pair[0], -abs(pair[1]), -pair[1]))
        if baseline and best > baseline * 1.05 and abs(proposed) < settings.max_skew_degrees:
            angle = proposed
    raster, inverse = prepare_raster(
        image, NewspaperSettings(deskew_degrees=angle, enhance_contrast=settings.enhance_contrast)
    )
    return raster, inverse, {"deskew_degrees": angle, "settings": settings.model_dump(mode="json")}


@dataclass(frozen=True)
class TextArea:
    kind: Literal["block", "column", "heading", "cell", "row"]
    bbox: Box
    lines: tuple[Box, ...]
    row: int | None = None
    column: int | None = None
    row_span: int = 1
    column_span: int = 1
    boundary_status: str = "detected"
    role: str | None = None


@dataclass(frozen=True)
class PageLayout:
    status: Literal["ready", "empty", "ambiguous"]
    image_size: tuple[int, int]
    areas: tuple[TextArea, ...] = ()
    reason: str | None = None
    separator_ranges: dict | None = None

    def crops(self, image: Image.Image) -> Iterator[tuple[Box, Image.Image]]:
        """Yield independent, unscaled line rasters in reading order."""
        if image.size != self.image_size:
            raise ValueError("Line crops require the original image dimensions")
        if self.status != "ready":
            return
        for area in self.areas:
            for box in area.lines:
                yield box, image.crop(box)

    def metadata(self) -> dict:
        return {
            "status": self.status,
            "reason": self.reason,
            "image_size": list(self.image_size),
            "separator_ranges": deepcopy(self.separator_ranges),
            "areas": [
                {
                    "kind": area.kind,
                    "bbox": list(area.bbox),
                    "lines": [list(box) for box in area.lines],
                    "area_id": f"block-1-{index + 1}",
                    "row": area.row,
                    "column": area.column,
                    "row_span": area.row_span,
                    "column_span": area.column_span,
                    "boundary_status": area.boundary_status,
                    "role": area.role,
                }
                for index, area in enumerate(self.areas)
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


def rule_spans(mask, extent, *, gap=0):
    # Count continuous ink strokes. Repeated glyphs often align across several rows,
    # but the whitespace between them is evidence against a table rule.
    stroke = bytes([255]) * max(1, (55 * extent + 99) // 100)
    data = mask.tobytes()
    found = []
    for offset in range(0, len(data), mask.width):
        row = data[offset : offset + mask.width]
        supported = stroke in row
        if not supported and gap:
            runs = spans((i for i, value in enumerate(row) if value), gap=gap)
            supported = any(
                end - start >= len(stroke) and row[start:end].count(255) >= (end - start) * 0.8
                for start, end in runs
            )
            if runs and not supported:
                supported = row.count(255) >= extent * 0.55 and max(
                    end - start for start, end in runs
                ) >= max(12, extent * 0.2)
        if supported:
            found.append(offset // mask.width)
    return spans(found)


def ruled_grid(mask, ink: Box, *, gap=0):
    left, top, right, bottom = ink
    horizontal = rule_spans(mask, right - left, gap=gap)
    vertical = rule_spans(mask.transpose(Image.Transpose.TRANSPOSE), bottom - top, gap=gap)
    if len(horizontal) < 2:
        return None
    if len(vertical) < 2:
        return horizontal, []  # Physical rows only; no invented cell columns.
    if (len(horizontal) - 1) * (len(vertical) - 1) > MAX_CELLS:
        raise LayoutUnavailable("Too many potential table cells")
    crossings = [
        mask.getpixel(((x0 + x1 - 1) // 2, (y0 + y1 - 1) // 2))
        for y0, y1 in horizontal
        for x0, x1 in vertical
    ]
    if crossings.count(255) * 2 < len(crossings):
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


def cell_regions(mask, horizontal, vertical):
    """Join only demonstrably absent borders; nonrectangular joins are unsafe."""
    nrows, ncols = len(horizontal) - 1, len(vertical) - 1
    parent = list(range(nrows * ncols))
    uncertain = set()

    def find(index):
        while parent[index] != index:
            index = parent[index]
        return index

    def boundary(a, b, strip, axis):
        projection = strip.getprojection()[axis]
        support = sum(bool(value) for value in projection) / max(1, len(projection))
        if support < 0.2:
            parent[find(b)] = find(a)
        elif support < 0.65:
            uncertain.update((a, b))

    for row in range(nrows):
        y0, y1 = horizontal[row][1], horizontal[row + 1][0]
        for column in range(ncols):
            x0, x1 = vertical[column][1], vertical[column + 1][0]
            index = row * ncols + column
            if column + 1 < ncols:
                edge = vertical[column + 1]
                boundary(index, index + 1, mask.crop((edge[0], y0, edge[1], y1)), 1)
            if row + 1 < nrows:
                edge = horizontal[row + 1]
                boundary(index, index + ncols, mask.crop((x0, edge[0], x1, edge[1])), 0)
    groups = {}
    for index in range(nrows * ncols):
        groups.setdefault(find(index), []).append(index)
    for members in groups.values():
        rows = [index // ncols for index in members]
        columns = [index % ncols for index in members]
        row, last_row, column, last_column = min(rows), max(rows), min(columns), max(columns)
        if len(members) != (last_row - row + 1) * (last_column - column + 1):
            raise LayoutUnavailable(
                "Missing borders form a nonrectangular cell; manual review required"
            )
        bounds = (
            vertical[column][1],
            horizontal[row][1],
            vertical[last_column + 1][0],
            horizontal[last_row + 1][0],
        )
        status = (
            "uncertain"
            if uncertain.intersection(members)
            else "spanning_candidate"
            if len(members) > 1
            else "ruled"
        )
        yield bounds, row, column, last_row - row + 1, last_column - column + 1, status


def table_areas(mask, grid):
    horizontal, vertical = grid
    if not vertical:
        areas = []
        for row, ((_, y0), (y1, _)) in enumerate(pairwise(horizontal)):
            lines, _ = line_boxes(mask, (0, y0, mask.width, y1), split=True)
            if section := area_for(lines, "row"):
                areas.append(
                    TextArea(
                        "row",
                        section.bbox,
                        section.lines,
                        row=row,
                        boundary_status="columns_unknown",
                    )
                )
        before, _ = line_boxes(mask, (0, 0, mask.width, horizontal[0][0]), split=False)
        after, _ = line_boxes(mask, (0, horizontal[-1][1], mask.width, mask.height), split=False)
        return ([area_for(before)] if before else []) + areas + ([area_for(after)] if after else [])
    top, bottom = horizontal[0][0], horizontal[-1][1]
    left, right = vertical[0][0], vertical[-1][1]
    for side in ((0, top, left, bottom), (right, top, mask.width, bottom)):
        if line_boxes(mask, side, split=False)[0]:
            raise LayoutUnavailable("Text beside the table has uncertain reading order")
    areas = []
    before, _ = line_boxes(mask, (0, 0, mask.width, top), split=False)
    if section := area_for(before):
        areas.append(section)
    for bounds, row, column, row_span, column_span, status in cell_regions(
        mask, horizontal, vertical
    ):
        lines, _ = line_boxes(mask, bounds, split=False)
        if section := area_for(lines, "cell"):
            areas.append(
                TextArea(
                    "cell",
                    bounds,
                    section.lines,
                    row,
                    column,
                    row_span,
                    column_span,
                    status,
                    "heading_candidate" if row == 0 and column_span == len(vertical) - 1 else None,
                )
            )
    after, _ = line_boxes(mask, (0, bottom, mask.width, mask.height), split=False)
    if section := area_for(after):
        areas.append(section)
    return areas


def detect_layout(
    image: Image.Image, category: Category, settings: LayoutSettings | None = None
) -> PageLayout:
    """Analyze newspaper columns or ruled archival tables and prepare original-pixel lines."""
    settings = settings or LayoutSettings()
    scale = min(1, ANALYSIS_EDGE / max(image.size))
    raster = (
        image.resize(
            tuple(max(1, round(side * scale)) for side in image.size), Image.Resampling.BOX
        )
        if scale < 1
        else image
    )
    mask, background = analysis_mask(raster, settings)
    ink = mask.getbbox()
    if ink is None:
        return PageLayout("empty", image.size, reason="No separated foreground ink")
    if background < 80:
        return PageLayout("ambiguous", image.size, reason="Dark background prevents line isolation")

    separator_ranges = None
    try:
        grid = ruled_grid(mask, ink, gap=settings.rule_gap) if category != "newspaper" else None
        if grid is not None:
            separator_ranges = {
                "coordinate_space": "layout_input",
                "reference_size": list(image.size),
                "horizontal": [
                    [start * image.height // raster.height, -(-end * image.height // raster.height)]
                    for start, end in grid[0]
                ],
                "vertical": [
                    [start * image.width // raster.width, -(-end * image.width // raster.width)]
                    for start, end in grid[1]
                ],
            }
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
                columns = []
                for group, spanning in groups:
                    bounds = envelope(group)
                    column = None
                    if not spanning:
                        column = next(
                            (
                                i
                                for i, box in enumerate(columns)
                                if min(bounds[2], box[2]) - max(bounds[0], box[0])
                                > 0.6 * min(bounds[2] - bounds[0], box[2] - box[0])
                            ),
                            None,
                        )
                        if column is None:
                            column = len(columns)
                            columns.append(bounds)
                    areas.append(
                        TextArea(
                            "heading" if spanning else "column" if len(groups) > 1 else "block",
                            bounds,
                            tuple(line.box for line in group),
                            column=column,
                        )
                    )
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
        return PageLayout(
            "ambiguous", image.size, reason=str(exc), separator_ranges=separator_ranges
        )

    if not areas:
        return PageLayout("empty", image.size, reason="No usable text lines")
    width, height = image.size
    w, h = raster.size

    def original(box):
        x0, y0, x1, y1 = box
        return x0 * width // w, y0 * height // h, -(-x1 * width // w), -(-y1 * height // h)

    uncertain = any(area.boundary_status == "uncertain" for area in areas)
    return PageLayout(
        "ambiguous" if uncertain else "ready",
        image.size,
        tuple(
            TextArea(
                area.kind,
                original(area.bbox),
                tuple(original(box) for box in area.lines),
                area.row,
                area.column,
                area.row_span,
                area.column_span,
                area.boundary_status,
                area.role,
            )
            for area in areas
        ),
        reason="Weak cell borders require manual review" if uncertain else None,
        separator_ranges=separator_ranges,
    )


def recognize_lines(
    layout: PageLayout,
    raster: Image.Image,
    recognize: Callable[[Image.Image], dict],
    device: str,
    category: Category = "newspaper",
) -> dict:
    """Send each crop to a line adapter and publish geometry on the source raster."""
    if layout.status != "ready":
        raise LayoutUnavailable(layout.reason or "Layout is not ready")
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
    payload = {
        **metadata,
        "text": "\n".join(fragment["text"] for fragment in fragments),
        "fragments": fragments,
        "errors": errors,
        "order_policy": "Reading order of the detected lines on the original page",
    }
    from genealogy_ocr.structure import attach_structure

    return attach_structure(payload, layout, category)
