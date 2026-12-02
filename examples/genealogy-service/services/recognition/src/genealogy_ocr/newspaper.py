"""Optional raster preparation for newspaper OCR."""

import math
from typing import Literal

from PIL import Image, ImageOps
from pydantic import Field

from genealogy_ocr.local import Model


class NewspaperSettings(Model):
    language: Literal["rus", "orus"] = "rus"
    deskew_degrees: float = Field(default=0, ge=-15, le=15, allow_inf_nan=False)
    enhance_contrast: bool = False


def prepare_raster(image, settings):
    if settings.enhance_contrast:
        image = ImageOps.autocontrast(ImageOps.grayscale(image)).convert("RGB")
    if settings.deskew_degrees == 0:
        return image, None
    # Pillow's affine transform maps output pixels to input pixels. Retain that same
    # matrix for OCR boxes, and center the original in an expanded white canvas.
    angle = math.radians(settings.deskew_degrees)
    c, s = math.cos(angle), math.sin(angle)
    width, height = image.size
    out_w = math.ceil(abs(c) * width + abs(s) * height)
    out_h = math.ceil(abs(s) * width + abs(c) * height)
    if out_w * out_h > 80000000:
        raise ValueError("Deskew canvas exceeds the OCR pixel limit")
    inverse = (
        c,
        -s,
        (width - c * out_w + s * out_h) / 2,
        s,
        c,
        (height - s * out_w - c * out_h) / 2,
    )
    return image.transform(
        (out_w, out_h),
        Image.Transform.AFFINE,
        inverse,
        resample=Image.Resampling.BICUBIC,
        fillcolor="white",
    ), inverse


def restore_geometry(payload, inverse, width, height):
    a, b, c, d, e, f = inverse
    structure = payload.get("document_structure")
    areas = structure.get("areas", []) if isinstance(structure, dict) else []
    line_entries = [{"bbox": box} for area in areas for box in area.get("lines", [])]
    native = payload.get("newspaper_native", {})
    for entries in (
        payload["fragments"],
        payload.get("text_layout", []),
        areas,
        line_entries,
        native.get("fragments", []),
        native.get("text_layout", []),
    ):
        for entry in entries:
            polygon = entry.get("polygon")
            corners = polygon
            if not corners and (box := entry.get("bbox")) is not None:
                left, top, right, bottom = box
                corners = [(left, top), (right, top), (right, bottom), (left, bottom)]
            if not corners:
                continue
            points = [(a * x + b * y + c, d * x + e * y + f) for x, y in corners]
            xs, ys = zip(*points, strict=True)
            x0, x1 = max(0, math.floor(min(xs))), min(width, math.ceil(max(xs)))
            y0, y1 = max(0, math.floor(min(ys))), min(height, math.ceil(max(ys)))
            entry["bbox"] = [x0, y0, x1, y1] if x0 < x1 and y0 < y1 else None
            if polygon:
                entry["polygon"] = (
                    [[min(width, max(0, x)), min(height, max(0, y))] for x, y in points]
                    if entry["bbox"] is not None
                    else None
                )
    if isinstance(structure, dict):
        if isinstance(structure.get("separator_ranges"), dict):
            structure["separator_ranges"]["coordinate_space"] = "prepared_raster"
            structure["separator_ranges"]["effective_to_original_affine"] = list(inverse)
        index = 0
        for area in areas:
            count = len(area.get("lines", []))
            area["lines"] = [entry["bbox"] for entry in line_entries[index : index + count]]
            index += count
        structure["image_size"] = [width, height]
        structure["effective_to_original_affine"] = list(inverse)
