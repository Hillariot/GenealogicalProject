"""Infer newspaper reading order from native OCR line geometry."""

import math
import subprocess
from bisect import bisect_left
from dataclasses import dataclass, replace
from itertools import pairwise
from statistics import median

from PIL import ImageOps

Box = tuple[int, int, int, int]


@dataclass
class Line:
    box: Box
    text: str
    fragments: list[dict]
    role: str | None = None
    review_status: str | None = None

    @property
    def center_y(self):
        return (self.box[1] + self.box[3]) / 2


def box_of(entry: dict, size: tuple[int, int]) -> Box | None:
    box = entry.get("bbox")
    if box is None and entry.get("polygon"):
        xs, ys = zip(*entry["polygon"], strict=True)
        box = (min(xs), min(ys), max(xs), max(ys))
    if box is None:
        return None
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= size[0] and 0 <= y0 < y1 <= size[1]):
        return None
    return math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)


def native_lines(payload: dict, engine: str, size: tuple[int, int]) -> list[Line]:
    native_fragments = payload.get("fragments")
    if not isinstance(native_fragments, list) or not isinstance(payload.get("text"), str):
        return []
    entries = native_fragments
    if engine == "tesseract":
        entries = [row for row in payload.get("text_layout", []) if row["kind"] == "line"]
    lines = []
    words = iter(native_fragments)
    for entry in entries:
        box = box_of(entry, size)
        if box is None:
            return []
        fragments = [entry]
        if engine == "tesseract":
            # TSV groups words in the same traversal as its line rows.
            fragments = [next(words, None) for _ in entry["text"].split()]
            if any(word is None or box_of(word, size) is None for word in fragments):
                return []
            if " ".join(word["text"] for word in fragments).split() != entry["text"].split():
                return []
        lines.append(Line(box, entry["text"], fragments, entry.get("role")))
    if engine == "tesseract" and next(words, None) is not None:
        return []
    if "\n".join(line.text for line in lines).split() != payload["text"].split():
        return []
    return lines


def envelope(lines: list[Line]) -> Box:
    left, top, right, bottom = zip(*(line.box for line in lines), strict=True)
    return min(left), min(top), max(right), max(bottom)


def find_gutter(lines: list[Line], height: float) -> int | None:
    if len(lines) < 6:
        return None
    x0, _, x1, _ = envelope(lines)
    # A gutter needs repeated text on both sides at comparable heights. Measuring
    # support near the cut avoids mistaking a ragged right margin for a gutter.
    reach = max(3 * height, (x1 - x0) / 4)
    rows = [(line.box, line.center_y) for line in lines]
    step = max(1, int(height / 4), (x1 - x0) // 512)
    best = (0, 0.0)
    gutter = None
    for x in range(x0 + step, x1, step):
        left, right, crossing = [], [], 0
        for (start, _, end, _), row in rows:
            if end <= x <= end + reach:
                left.append((row, x - end))
            elif start - reach <= x <= start:
                right.append((row, start - x))
            elif start < x < end:
                crossing += 1
        right.sort()
        ys = [y for y, _ in right]
        used, clearances = set(), []
        for y, distance in sorted(left):
            at = bisect_left(ys, y)
            choices = [
                i
                for i in (at - 1, at, at + 1)
                if 0 <= i < len(right) and i not in used and abs(right[i][0] - y) <= height
            ]
            if choices:
                match = min(choices, key=lambda i: (abs(right[i][0] - y), i))
                used.add(match)
                clearances.append(min(distance, right[match][1]))
        if len(clearances) < 3 or crossing >= len(clearances):
            continue
        clearance = median(clearances)
        if clearance < height / 3:
            continue
        score = (len(clearances) - crossing, clearance)
        if score > best:
            gutter, best = x, score
    return gutter


def edge_strip(lines: list[Line], width: int, height: float) -> list[Line]:
    """Flag a narrow, detached strip at a raster edge for review."""
    for mirrored in (False, True):
        boxes = [
            (width - line.box[2], width - line.box[0], index)
            if mirrored
            else (line.box[0], line.box[2], index)
            for index, line in enumerate(lines)
        ]
        boxes.sort()
        if boxes[0][0] > height:
            continue
        end = 0
        for i, ((_, right, _), (next_left, _, _)) in enumerate(pairwise(boxes), 1):
            end = max(end, right)
            if end > width * 0.13 or len(boxes) - i < 4:
                break
            if (
                next_left - end >= max(5 * height, width * 0.12)
                and max(box[1] for box in boxes[i:]) - next_left >= width * 0.45
            ):
                return [lines[index] for _, _, index in boxes[:i]]
    return []


def separate_crossing_rows(lines, gutter, height, size):
    """Split only at a measured gap between native words; retain uncertain rows."""
    if gutter is None:
        return lines, []
    left = [line.center_y for line in lines if line.box[2] <= gutter]
    right = [line.center_y for line in lines if line.box[0] >= gutter]
    top, bottom = max(min(left), min(right)), min(max(left), max(right))
    clean, review = [], []
    for line in lines:
        if (
            not line.box[0] < gutter < line.box[2]
            or line.role in {"heading", "heading_candidate"}
            or (line.text.isupper() and len(line.text.split()) < 6)
            or line.box[3] - line.box[1] > 1.25 * height
            or not top < line.center_y < bottom
            or any(
                min(abs(y - line.center_y) for y in side) > 2.5 * height for side in (left, right)
            )
        ):
            clean.append(line)
            continue
        words = [(box_of(word, size), word) for word in line.fragments]
        split = next((i for i, (box, _) in enumerate(words) if box[0] >= gutter), len(words))
        if (
            0 < split < len(words)
            and max(box[2] for box, _ in words[:split]) <= gutter
            and all(box[0] >= gutter for box, _ in words[split:])
            and min(box[0] for box, _ in words[split:]) - max(box[2] for box, _ in words[:split])
            >= height
        ):
            for row in (words[:split], words[split:]):
                boxes, fragments = zip(*row, strict=True)
                x0, y0, x1, y1 = zip(*boxes, strict=True)
                clean.append(
                    Line(
                        (min(x0), min(y0), max(x1), max(y1)),
                        " ".join(word["text"] for word in fragments),
                        list(fragments),
                    )
                )
        else:
            review.append(replace(line, review_status="review_required"))
    return clean, review


def reading_groups(
    lines: list[Line], height: float, hint: int | None = None, depth: int = 0
) -> list[tuple[list[Line], bool]]:
    if not lines:
        return []
    ordered = sorted(lines, key=lambda line: (line.center_y, line.box[0]))
    if depth >= 8:
        return [(ordered, False)]
    gutter = find_gutter(lines, height) or hint
    if gutter is None:
        return [(ordered, False)]
    left = [line for line in ordered if line.box[2] <= gutter]
    right = [line for line in ordered if line.box[0] >= gutter]
    spanning = [line for line in ordered if line.box[0] < gutter < line.box[2]]
    if not left or not right:
        return [(ordered, False)]
    if not spanning:
        return reading_groups(left, height, depth=depth + 1) + reading_groups(
            right, height, depth=depth + 1
        )

    bands: list[list[Line]] = []
    band_bottom = -height
    for line in spanning:
        if not bands or line.box[1] > band_bottom + height / 2:
            bands.append([])
            band_bottom = line.box[3]
        bands[-1].append(line)
        band_bottom = max(band_bottom, line.box[3])

    groups = []
    body = sorted(left + right, key=lambda line: line.center_y)
    for band in bands:
        boundary = band[0].center_y
        before = [line for line in body if line.center_y < boundary]
        body = [line for line in body if line.center_y >= boundary]
        groups.extend(reading_groups(before, height, hint=gutter, depth=depth + 1))
        groups.append((band, True))
    groups.extend(reading_groups(body, height, hint=gutter, depth=depth + 1))
    return groups


def intersection(a: Box, b: Box) -> int:
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def translate(entry: dict, x: int, y: int) -> dict:
    shifted = entry.copy()
    if entry.get("bbox") is not None:
        x0, y0, x1, y1 = entry["bbox"]
        shifted["bbox"] = [x0 + x, y0 + y, x1 + x, y1 + y]
    if entry.get("polygon") is not None:
        shifted["polygon"] = [[px + x, py + y] for px, py in entry["polygon"]]
    return shifted


def recognize_crop(raster, crop: Box, padding: int, seeds: list[Line], engine: str, recognize):
    image = ImageOps.expand(raster.crop(crop), padding, fill="white")
    try:
        payload = recognize(image)
        local = [] if payload.get("errors") else native_lines(payload, engine, image.size)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return []
    x, y = crop[0] - padding, crop[1] - padding
    lines = []
    for line in local:
        x0, y0, x1, y1 = line.box
        box = (x0 + x, y0 + y, x1 + x, y1 + y)
        if intersection(box, crop) != (x1 - x0) * (y1 - y0):
            return []
        fragments = [translate(fragment, x, y) for fragment in line.fragments]
        if any(box_of(fragment, raster.size) is None for fragment in fragments):
            return []
        lines.append(Line(box, line.text, fragments, line.role))

    # Keep the page pass when a crop loses a native word or line, or returns
    # the same box twice. Count each crop box at most once in the coverage test.
    boxes = {box_of(fragment, raster.size) for line in lines for fragment in line.fragments}
    if len(boxes) != sum(len(line.fragments) for line in lines):
        return []
    if sum(len(line.text.split()) for line in lines) < sum(
        len(line.text.split()) for line in seeds
    ):
        return []
    for seed in seeds:
        for fragment in seed.fragments:
            box = box_of(fragment, raster.size)
            area = (box[2] - box[0]) * (box[3] - box[1])
            match = max(boxes, key=lambda found: intersection(box, found), default=None)
            if match is None or intersection(box, match) * 4 < area * 3:
                return []
            boxes.remove(match)
    return sorted(lines, key=lambda line: (line.center_y, line.box[0]))


def recover_crossing_rows(lines, raster, gutter, padding, engine, recognize):
    """Verify a split of indivisible provider lines using disjoint raster crops."""
    recovered, unresolved = [], []
    for line in lines:
        x0, y0, x1, y1 = line.box
        left = recognize_crop(raster, (x0, y0, gutter, y1), padding, [], engine, recognize)
        right = recognize_crop(raster, (gutter, y0, x1, y1), padding, [], engine, recognize)
        if (
            len(left) == len(right) == 1
            and (left[0].text + " " + right[0].text).split() == line.text.split()
        ):
            recovered.extend(left + right)
        else:
            unresolved.append(line)
    return recovered, unresolved


def recognize_columns(payload: dict, raster, engine: str, recognize) -> dict:
    native = native_lines(payload, engine, raster.size)
    if not native:
        return payload
    height = median(line.box[3] - line.box[1] for line in native)
    strip = edge_strip(native, raster.width, height)
    strip_ids = {id(line) for line in strip}
    lines = [line for line in native if id(line) not in strip_ids]
    gutter = find_gutter(lines, height)
    clean, mixed = separate_crossing_rows(lines, gutter, height, raster.size)
    pad = max(2, int(height / 2))
    if mixed and engine != "tesseract":
        recovered, mixed = recover_crossing_rows(mixed, raster, gutter, pad, engine, recognize)
        clean.extend(recovered)
    groups = reading_groups(clean, height, hint=gutter)
    if len(groups) == 1 and not (strip or mixed):
        return payload
    if gutter is None and len(groups) == 1:
        groups = [(clean, False)]
    groups.extend(([line], False) for line in mixed)
    if strip:
        groups.append(([replace(line, review_status="review_required") for line in strip], False))

    bounds = [envelope(group) for group, _ in groups]
    expanded = [
        (
            max(0, x0 - pad),
            max(0, y0 - pad),
            min(raster.width, x1 + pad),
            min(raster.height, y1 + pad),
        )
        for x0, y0, x1, y1 in bounds
    ]
    layout, fragments, paragraphs, areas = [], [], [], []
    for index, (seeds, spanning) in enumerate(groups):
        # Rectangular crops must be disjoint. If neighboring text overlaps an
        # area even without padding, retain its own page-pass fragments.
        region_lines = []
        for boxes in (expanded, bounds):
            crop = boxes[index]
            if (
                gutter is not None
                and not any(line.review_status for line in seeds)
                and not any(intersection(crop, box) for i, box in enumerate(boxes) if i != index)
            ):
                region_lines = recognize_crop(raster, crop, pad, seeds, engine, recognize)
                break
        chosen = region_lines or seeds
        review_reason = (
            "possible_adjacent_page"
            if strip and index == len(groups) - 1
            else "unresolved_crossing_row"
            if any(line.review_status for line in chosen)
            else None
        )
        block = f"block-1-{index + 1}"
        area = {"source": "crop" if region_lines else "page", "spanning": spanning}
        if review_reason:
            area.update(block_id=block, review_reason=review_reason)
        areas.append(area)
        paragraph = "\n".join(line.text for line in chosen)
        paragraphs.append(paragraph)
        layout.append(
            {
                "kind": "block",
                "text": paragraph,
                "bbox": list(envelope(chosen)),
                "fragment_id": block,
                "role": "heading_candidate" if spanning else None,
                "review_status": chosen[0].review_status,
            }
        )
        for row, line in enumerate(chosen, 1):
            line_id = f"line-1-{index + 1}-1-{row}"
            role = line.role or ("heading_candidate" if spanning else None)
            if engine == "tesseract":
                layout.append(
                    {
                        "kind": "line",
                        "text": line.text,
                        "bbox": list(line.box),
                        "fragment_id": line_id,
                        "parent_id": block,
                        "role": role,
                        "review_status": line.review_status,
                    }
                )
                fragments.extend(
                    dict(word, parent_id=line_id, review_status=line.review_status)
                    for word in line.fragments
                )
            else:
                fragments.append(
                    dict(
                        line.fragments[0],
                        parent_id=block,
                        role=role,
                        review_status=line.review_status,
                    )
                )
    return {
        **payload,
        "text": "\n\n".join(paragraphs),
        "fragments": fragments,
        "text_layout": layout,
        "order_policy": "Newspaper columns left to right, lines top to bottom, spanning text between sections",
        "newspaper_areas": areas,
        "newspaper_native": {
            "text": payload["text"],
            "fragments": [entry.copy() for entry in payload["fragments"]],
            "text_layout": [entry.copy() for entry in payload.get("text_layout", [])],
        },
    }
