"""Local Pillow/OpenCV preparation of independent OCR/HTR experiment variants."""

import argparse
import hashlib
import io
import json
import platform
import warnings
from pathlib import Path
from typing import Annotated, Literal

import cv2
import numpy as np
from PIL import Image, ImageEnhance, UnidentifiedImageError
from PIL import __version__ as pillow_version
from pydantic import Field, field_validator, model_validator

from devbridge.config import Identifier, Model, relative_path, safe_path
from devbridge.errors import DevBridgeError
from devbridge.storage import LocalStorage

Finite = Annotated[float, Field(allow_inf_nan=False)]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
FORMATS = {"JPEG": ".jpg", "PNG": ".png", "TIFF": ".tiff"}
INTERPOLATION = {
    "nearest": cv2.INTER_NEAREST,
    "linear": cv2.INTER_LINEAR,
    "cubic": cv2.INTER_CUBIC,
    "area": cv2.INTER_AREA,
    "lanczos": cv2.INTER_LANCZOS4,
}


class Binarization(Model):
    method: Literal["otsu", "adaptive"]
    block_size: Annotated[int, Field(strict=True, ge=3, le=101)] = 31
    c: Finite = 11

    @field_validator("block_size")
    @classmethod
    def odd_block(cls, value):
        if value % 2 == 0:
            raise ValueError("block_size must be odd")
        return value


class Variant(Model):
    name: Identifier
    kind: Literal["original", "processed"] = "processed"
    rotation_deg: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)] | None = None
    contrast_factor: Annotated[float, Field(gt=0, le=5, allow_inf_nan=False)] | None = None
    denoise_kernel: Annotated[int, Field(strict=True, ge=3, le=9)] | None = None
    binarization: Binarization | None = None
    scale: Annotated[float, Field(ge=0.1, le=4, allow_inf_nan=False)] | None = None
    interpolation: Literal["nearest", "linear", "cubic", "area", "lanczos"] = "cubic"

    @model_validator(mode="after")
    def coherent(self):
        if self.denoise_kernel is not None and self.denoise_kernel % 2 == 0:
            raise ValueError("denoise_kernel must be odd")
        if self.kind == "original" and any(
            value is not None
            for value in (
                self.rotation_deg,
                self.contrast_factor,
                self.denoise_kernel,
                self.binarization,
                self.scale,
            )
        ):
            raise ValueError("original variant cannot apply operations")
        return self


class Config(Model):
    schema_version: Literal["1.0"] = "1.0"
    variants: list[Variant] = Field(min_length=1)
    max_pixels: PositiveInt = 50_000_000
    max_input_bytes: PositiveInt = 250_000_000

    @model_validator(mode="after")
    def unique(self):
        if len({v.name for v in self.variants}) != len(self.variants):
            raise ValueError("variant names must be unique")
        return self


class Region(Model):
    region_id: Identifier
    bbox: tuple[int, int, int, int]
    reading_order: Annotated[int, Field(strict=True, ge=0)]

    @field_validator("bbox", mode="before")
    @classmethod
    def pixels(cls, value):
        if not isinstance(value, (list, tuple)) or any(type(v) is not int for v in value):
            raise ValueError("bbox requires integer pixels")
        return value

    @model_validator(mode="after")
    def bounds(self):
        x0, y0, x1, y1 = self.bbox
        if not (0 <= x0 < x1 and 0 <= y0 < y1):
            raise ValueError("bbox requires positive area and nonnegative origin")
        return self


class Page(Model):
    image_id: Identifier
    path: str
    frame_index: Annotated[int, Field(strict=True, ge=0)] = 0
    expected_sha256: Digest | None = None
    regions: list[Region] = Field(default_factory=list)

    @field_validator("path")
    @classmethod
    def local(cls, value):
        return relative_path(value)

    @model_validator(mode="after")
    def unique(self):
        if len({r.region_id for r in self.regions}) != len(self.regions):
            raise ValueError("region IDs must be unique")
        if len({r.reading_order for r in self.regions}) != len(self.regions):
            raise ValueError("reading order must be unique")
        return self


class Batch(Model):
    schema_version: Literal["1.0"] = "1.0"
    pages: list[Page] = Field(min_length=1)

    @model_validator(mode="after")
    def unique(self):
        if len({p.image_id for p in self.pages}) != len(self.pages):
            raise ValueError("image IDs must be unique; each TIFF frame needs its own ID")
        return self


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_digest(value: dict) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )


def rgb8(image: Image.Image) -> Image.Image:
    if image.mode not in {"1", "L", "P", "RGB", "RGBA", "LA", "CMYK"}:
        raise ValueError(f"processed variants require 8-bit input; got {image.mode}")
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, "white")
        return Image.alpha_composite(background, rgba).convert("RGB")
    return image.convert("RGB")


def transform(image: Image.Image, variant: Variant, max_pixels: int):
    """Only library operations; return pixels and pixel-center affine mapping."""
    pixels = np.asarray(rgb8(image))
    mapping = np.eye(3)
    interpolation = INTERPOLATION[variant.interpolation]
    if variant.rotation_deg is not None:
        height, width = pixels.shape[:2]
        rotation = cv2.getRotationMatrix2D(
            ((width - 1) / 2, (height - 1) / 2), variant.rotation_deg, 1.0
        )
        pixels = cv2.warpAffine(
            pixels,
            rotation,
            (width, height),
            flags=interpolation,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(255, 255, 255),
        )
        mapping[:2] = rotation
    if variant.contrast_factor is not None:
        enhanced = ImageEnhance.Contrast(Image.fromarray(pixels)).enhance(variant.contrast_factor)
        pixels = np.asarray(enhanced)
    if variant.denoise_kernel is not None:
        pixels = cv2.medianBlur(pixels, variant.denoise_kernel)
    if variant.binarization is not None:
        gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
        options = variant.binarization
        if options.method == "otsu":
            _, pixels = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        else:
            pixels = cv2.adaptiveThreshold(
                gray,
                255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                options.block_size,
                options.c,
            )
    if variant.scale is not None:
        height, width = pixels.shape[:2]
        size = (max(1, round(width * variant.scale)), max(1, round(height * variant.scale)))
        if size[0] * size[1] > max_pixels:
            raise ValueError("resized image exceeds max_pixels")
        pixels = cv2.resize(pixels, size, interpolation=interpolation)
        sx, sy = size[0] / width, size[1] / height
        mapping = np.array([[sx, 0, (sx - 1) / 2], [0, sy, (sy - 1) / 2], [0, 0, 1]]) @ mapping
    return Image.fromarray(pixels), mapping


def process_page(page: Page, input_root: Path, store: LocalStorage, config: Config) -> dict:
    source_path = safe_path(input_root, page.path)
    if source_path.stat().st_size > config.max_input_bytes:
        raise ValueError("source exceeds max_input_bytes")
    raw = source_path.read_bytes()
    source_hash = sha256(raw)
    if page.expected_sha256 and page.expected_sha256 != source_hash:
        raise ValueError("source checksum does not match expected_sha256")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in FORMATS:
                raise ValueError(f"unsupported image format: {image.format}")
            image.seek(page.frame_index)
            if image.width * image.height > config.max_pixels:
                raise ValueError("source frame exceeds max_pixels")
            image.load()
            source = {
                "image_id": page.image_id,
                "path": page.path,
                "sha256": source_hash,
                "format": image.format,
                "frame_index": page.frame_index,
                "width": image.width,
                "height": image.height,
                "mode": image.mode,
                "frame_count": getattr(image, "n_frames", 1),
                "exif_orientation": image.getexif().get(274),
            }
            for region in page.regions:
                if region.bbox[2] > image.width or region.bbox[3] > image.height:
                    raise ValueError(f"region outside original frame: {region.region_id}")
            frame = image.copy()
    artifacts, errors = [], []
    for variant in config.variants:
        for region in [None, *sorted(page.regions, key=lambda r: r.reading_order)]:
            unit = "page" if region is None else f"regions/{region.region_id}"
            prefix = f"{page.image_id}/{variant.name}/{unit}"
            try:
                if variant.kind == "original" and region is None:
                    data, suffix, size = raw, FORMATS[source["format"]], frame.size
                    mapping = np.eye(3)
                    conversion = "byte-for-byte source container; selected frame recorded"
                else:
                    selected = frame if region is None else frame.crop(region.bbox)
                    output, mapping = transform(selected, variant, config.max_pixels)
                    if region is not None:
                        x0, y0, _, _ = region.bbox
                        mapping = mapping @ np.array([[1, 0, -x0], [0, 1, -y0], [0, 0, 1]])
                    buffer = io.BytesIO()
                    output.save(buffer, format="PNG", compress_level=9)
                    data, suffix, size = buffer.getvalue(), ".png", output.size
                    conversion = "RGB8; alpha on white; no EXIF transpose or ICC conversion; PNG"
                key = prefix + suffix
                metadata = {
                    "schema_version": "1.0",
                    "source": source,
                    "variant": variant.model_dump(mode="json"),
                    "config_sha256": json_digest(config.model_dump(mode="json")),
                    "libraries": library_versions(),
                    "implementation_sha256": sha256(Path(__file__).read_bytes()),
                    "region": None if region is None else region.model_dump(mode="json"),
                    "conversion": conversion,
                    "output": {
                        "path": key,
                        "sha256": sha256(data),
                        "width": size[0],
                        "height": size[1],
                    },
                    "original_to_output": mapping.tolist(),
                    "output_to_original": np.linalg.inv(mapping).tolist(),
                }
                store.write_bytes(key, data)
                store.write(prefix + ".json", metadata)
                artifacts.append(prefix + ".json")
            except (ValueError, OSError, cv2.error) as exc:
                errors.append(
                    {
                        "variant": variant.name,
                        "unit": unit,
                        "code": type(exc).__name__,
                        "message": str(exc),
                    }
                )
    return {"image_id": page.image_id, "source": source, "artifacts": artifacts, "errors": errors}


def library_versions() -> dict:
    return {
        "python": platform.python_version(),
        "pillow": pillow_version,
        "opencv": cv2.__version__,
        "numpy": np.__version__,
    }


def prepare(batch: Batch, config: Config, input_root: Path, output_root: Path) -> dict:
    """Reserve a new output directory; never overwrite originals or prior experiments."""
    input_root, output_root = input_root.resolve(), output_root.resolve()
    for page in batch.pages:
        safe_path(input_root, page.path)
    output_root.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output_root)
    pages = []
    for page in batch.pages:
        try:
            pages.append(process_page(page, input_root, store, config))
        except (
            ValueError,
            OSError,
            EOFError,
            UnidentifiedImageError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            cv2.error,
        ) as exc:
            pages.append(
                {
                    "image_id": page.image_id,
                    "artifacts": [],
                    "errors": [{"code": type(exc).__name__, "message": str(exc)}],
                }
            )
    summary = {
        "schema_version": "1.0",
        "status": "failed" if any(p["errors"] for p in pages) else "success",
        "configuration": config.model_dump(mode="json"),
        "config_sha256": json_digest(config.model_dump(mode="json")),
        "batch": batch.model_dump(mode="json"),
        "libraries": library_versions(),
        "implementation_sha256": sha256(Path(__file__).read_bytes()),
        "pages": pages,
    }
    store.write("manifest.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["page", "batch"])
    parser.add_argument("--input-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New experiment directory")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, help="Batch JSON, explicit pages")
    parser.add_argument("--image", help="Path relative to input-root")
    parser.add_argument("--image-id")
    parser.add_argument("--frame-index", type=int, default=0)
    parser.add_argument("--regions", type=Path, help="JSON array of manually selected regions")
    args = parser.parse_args()
    try:
        config = Config.model_validate_json(args.config.read_text(encoding="utf-8-sig"))
        if args.command == "batch":
            if not args.manifest:
                parser.error("batch requires --manifest")
            batch = Batch.model_validate_json(args.manifest.read_text(encoding="utf-8-sig"))
        else:
            if not args.image or not args.image_id:
                parser.error("page requires --image and --image-id")
            regions = (
                json.loads(args.regions.read_text(encoding="utf-8-sig")) if args.regions else []
            )
            batch = Batch(
                pages=[
                    Page(
                        image_id=args.image_id,
                        path=args.image,
                        frame_index=args.frame_index,
                        regions=regions,
                    )
                ]
            )
        result = prepare(batch, config, args.input_root, args.output)
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "pages": len(result["pages"]),
                    "manifest": str(args.output / "manifest.json"),
                },
                ensure_ascii=False,
            )
        )
        return 0 if result["status"] == "success" else 1
    except (ValueError, OSError, DevBridgeError) as exc:
        parser.exit(2, f"Image preparation: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
