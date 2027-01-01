"""Experiment-only OCR adapters returning the existing benchmark Result v1.0."""

import csv
import hashlib
import io
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Annotated, Literal
from xml.etree import ElementTree

from pydantic import Field, field_validator, model_serializer, model_validator

from genealogy_ocr.data import (
    Result,
    Sample,
    digest_file,
    digest_json,
    validate_result,
)
from genealogy_ocr.layout import (
    LayoutSettings,
    LayoutUnavailable,
    detect_layout,
    prepare_layout_raster,
    recognize_lines,
)
from genealogy_ocr.local import LocalStorage, Model, relative_path, safe_path
from genealogy_ocr.newspaper import NewspaperSettings, prepare_raster, restore_geometry
from genealogy_ocr.newspaper_columns import recognize_columns
from genealogy_ocr.structure import attach_structure

LOGGER = logging.getLogger(__name__)
MODEL_IDS = {
    "tesseract": "tesseract/rus",
    "rapidocr": "PP-OCRv6_small_det+PP-OCRv6_tiny_rec_cyrillic",
    "metric-htr": "PP-OCRv6_small_det+achimrabus/crnn-ctc-russian",
    "gpu-node-manuscript": "konstantinkozhin/manuscript-ocr",
    "gpu-node-crnn": "achimrabus/crnn-ctc-russian",
    "gpu-node-kansallis": "Kansallisarkisto/cyrillic-large-handwritten",
    "paddleocr": "PP-OCRv5_mobile_det+cyrillic_PP-OCRv5_mobile_rec",
    "easyocr": "craft_mlt_25k+cyrillic_g2",
    "trocr-ru": "raxtemur/trocr-base-ru",
    "qwen3-vl-2b": "Qwen/Qwen3-VL-2B-Instruct",
}


class EngineConfig(Model):
    engine: Literal[
        "tesseract",
        "rapidocr",
        "paddleocr",
        "easyocr",
        "trocr-ru",
        "qwen3-vl-2b",
        "metric-htr",
        "gpu-node-manuscript",
        "gpu-node-crnn",
        "gpu-node-kansallis",
    ]
    weights: str
    device: Annotated[str, Field(pattern=r"^(cpu|cuda:[0-9]+)$")] = "cpu"
    timeout_seconds: Annotated[float, Field(gt=0, le=3600, allow_inf_nan=False)] = 120
    executable: str = "tesseract"
    psm: Annotated[int, Field(strict=True, ge=3, le=13)] = 3
    batch_size: Annotated[int, Field(strict=True, ge=1, le=64)] = 1
    decoder: Literal["greedy", "beamsearch"] = "greedy"
    input_scope: Literal["page", "line", "region"] = "page"
    max_new_tokens: Annotated[int, Field(strict=True, ge=16, le=2048)] = 512
    max_pixels: Annotated[int, Field(strict=True, ge=4096, le=1048576)] = 262144
    newspaper: NewspaperSettings | None = None
    layout: LayoutSettings | None = None

    @model_serializer(mode="wrap")
    def omit_unused_newspaper(self, handler):
        data = handler(self)
        if self.newspaper is None:
            data.pop("newspaper", None)
        if self.layout is None:
            data.pop("layout", None)
        return data

    @property
    def model_id(self) -> str:
        if self.newspaper and self.newspaper.language == "orus":
            return "tesseract/orus"
        return MODEL_IDS[self.engine]

    @field_validator("weights")
    @classmethod
    def local_weights(cls, value):
        return relative_path(value)

    @model_validator(mode="after")
    def cpu_tesseract(self):
        if (
            self.layout
            and self.newspaper
            and (self.layout.auto_deskew or self.layout.enhance_contrast)
            and (self.newspaper.deskew_degrees or self.newspaper.enhance_contrast)
        ):
            raise ValueError("Select raster preparation in layout or newspaper settings, not both")
        if self.newspaper is not None and (
            self.input_scope != "page"
            or self.engine not in {"tesseract", "rapidocr"}
            or (self.engine == "tesseract" and self.psm not in {3, 4})
            or (self.engine == "rapidocr" and self.newspaper.language != "rus")
        ):
            raise ValueError(
                "Newspaper mode requires page-level Tesseract PSM 3 or 4 or RapidOCR rus"
            )
        if self.engine.startswith("gpu-node-"):
            scope = "page" if self.engine == "gpu-node-manuscript" else "line"
            if self.input_scope != scope or self.device == "cpu":
                raise ValueError(f"GPU OCR adapter requires {scope} input and a CUDA device")
        if self.engine == "trocr-ru" and self.input_scope != "line":
            raise ValueError("TrOCR requires an explicitly registered single-line crop")
        if self.engine == "metric-htr" and self.input_scope != "page":
            raise ValueError("Metric HTR requires page input")
        if self.engine in {"tesseract", "rapidocr", "metric-htr"} and self.device != "cpu":
            raise ValueError(f"{self.engine} adapter supports CPU only")
        if self.engine == "tesseract" and self.psm == 12:
            raise ValueError("PSM 12 requires an additional OSD model; use PSM 3..11 or 13")
        return self


def weight_inventory(config: EngineConfig, root: Path) -> tuple[Path, dict]:
    if config.engine.startswith("gpu-node-"):
        raise ValueError("GPU OCR is executed by the Backend remote OCR adapter")
    directory = safe_path(root, config.weights).resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"Local weights directory missing: {directory}")
    if config.engine == "tesseract":
        language = config.newspaper.language if config.newspaper else "rus"
        paths = [directory / f"{language}.traineddata"]
    elif config.engine == "rapidocr":
        from genealogy_ocr.rapid import DETECTOR, RECOGNIZER

        paths = [directory / DETECTOR, directory / RECOGNIZER]
    elif config.engine == "metric-htr":
        from genealogy_ocr.metric import WEIGHT_FILES

        paths = [directory / filename for filename in WEIGHT_FILES]
    elif config.engine == "easyocr":
        paths = [directory / "craft_mlt_25k.pth", directory / "cyrillic_g2.pth"]
    elif config.engine in {"trocr-ru", "qwen3-vl-2b"}:
        from genealogy_ocr.generative import snapshot_files

        paths = snapshot_files(directory, config.engine)
    else:
        import yaml

        paths = []
        for name, expected in [
            ("detector", "PP-OCRv5_mobile_det"),
            ("recognizer", "cyrillic_PP-OCRv5_mobile_rec"),
        ]:
            model_dir = safe_path(directory, name)
            info = yaml.safe_load(safe_path(model_dir, "inference.yml").read_text(encoding="utf-8"))
            if info.get("Global", {}).get("model_name") != expected:
                raise ValueError(f"Expected {expected} in {name}/inference.yml")
            if not (model_dir / "inference.pdiparams").is_file() or not any(
                (model_dir / f"inference.{suffix}").is_file() for suffix in ["json", "pdmodel"]
            ):
                raise FileNotFoundError(f"Incomplete local Paddle inference model: {model_dir}")
            paths.extend(
                model_dir / filename
                for filename in [
                    "inference.yml",
                    "inference.pdiparams",
                    "inference.json",
                    "inference.pdmodel",
                ]
                if (model_dir / filename).is_file()
            )
    inventory = {}
    for path in paths:
        relative = path.relative_to(directory).as_posix()
        checked = safe_path(directory, relative)
        if checked.is_symlink() or checked.is_junction():
            raise ValueError("Weight files cannot be symlinks/junctions")
        inventory[relative] = digest_file(checked)
    return directory, inventory


def tesseract(config: EngineConfig, image: Path, weights: Path, work: Path) -> dict:
    executable = shutil.which(config.executable)
    if executable is None:
        raise FileNotFoundError(f"Tesseract executable not found: {config.executable}")
    deadline = time.monotonic() + config.timeout_seconds
    version = subprocess.run(
        [executable, "--version"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=config.timeout_seconds,
        check=True,
    )
    version_text = (version.stdout or version.stderr).splitlines()[0]
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired([executable], config.timeout_seconds)
    base = work / "tesseract"
    process = subprocess.run(
        [
            executable,
            str(image),
            str(base),
            "--tessdata-dir",
            str(weights),
            "-l",
            config.newspaper.language if config.newspaper else "rus",
            "--oem",
            "1",
            "--psm",
            str(config.psm),
            "-c",
            "tessedit_create_txt=1",
            "-c",
            "tessedit_create_tsv=1",
            *(["-c", "tessedit_create_hocr=1"] if config.newspaper else []),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=remaining,
        check=True,
    )
    rows = csv.DictReader(
        io.StringIO(base.with_suffix(".tsv").read_text(encoding="utf-8")),
        delimiter="\t",
        quoting=csv.QUOTE_NONE,
    )
    if not {"level", "text", "left", "top", "width", "height", "conf"} <= set(
        rows.fieldnames or []
    ):
        raise ValueError("Unexpected Tesseract TSV header")
    fragments = []
    layout = {}
    words = defaultdict(list)
    levels = {3: "block", 4: "line"}
    for row in rows:
        level = int(row["level"])
        # Full TSV headers carry the hierarchy. Older fixtures may contain only word fields.
        for layout_level, keys in (
            (3, ("page_num", "block_num")),
            (4, ("page_num", "block_num", "par_num", "line_num")),
        ):
            key = (layout_level, *(row.get(name) for name in keys))
            if None in key:
                continue
            if level == layout_level:
                x, y, w, h = (int(row[name]) for name in ("left", "top", "width", "height"))
                layout[key] = [x, y, x + w, y + h]
            elif level == 5 and row["text"]:
                words[key].append(row["text"])
        if level != 5 or row["text"] == "":
            continue
        x, y, w, h = (int(row[key]) for key in ["left", "top", "width", "height"])
        confidence = float(row["conf"])
        fragments.append(
            {
                "text": row["text"],
                "bbox": [x, y, x + w, y + h],
                "polygon": None,
                "confidence": None if confidence == -1 else confidence,
                **(
                    {
                        "_layout": (
                            4,
                            *(row[key] for key in ("page_num", "block_num", "par_num", "line_num")),
                        )
                    }
                    if config.newspaper
                    else {}
                ),
            }
        )
    payload = {
        "text": base.with_suffix(".txt").read_text(encoding="utf-8"),
        "fragments": fragments,
        "text_layout": [
            {"kind": levels[key[0]], "text": " ".join(words[key]), "bbox": bbox}
            for key, bbox in layout.items()
            if key in words
        ],
        "engine_version": version_text,
        "device": "cpu",
        "confidence_scale": "Tesseract native 0..100; -1 is unavailable",
        "executable_sha256": digest_file(Path(executable)),
        "diagnostics": process.stderr[-4000:],
    }
    if config.newspaper:
        block_lines = defaultdict(list)
        for key in layout:
            if key[0] == 4 and key in words:
                block_lines[key[1:3]].append(" ".join(words[key]))
        # hOCR and TSV use the same native block and line traversal.
        try:
            labels = hocr_labels(base.with_suffix(".hocr"), layout)
        except (OSError, ValueError, ElementTree.ParseError):
            labels = {}
            payload["errors"] = [
                {"code": "newspaper_hocr_unavailable", "message": "Heading metadata unavailable"}
            ]
        for entry, key in zip(
            payload["text_layout"], (key for key in layout if key in words), strict=True
        ):
            entry["fragment_id"] = layout_id(key)
            if key[0] == 3:
                entry["text"] = "\n".join(block_lines[key[1:3]]) or entry["text"]
            else:
                entry["parent_id"] = layout_id((3, *key[1:3]))
                entry["role"] = labels.get(tuple(entry["bbox"]))
        for fragment in fragments:
            row = fragment.pop("_layout")
            fragment["parent_id"] = layout_id(row)
        payload["order_policy"] = "Tesseract native block and line traversal"
    return payload


def layout_id(key):
    return ("block-" if key[0] == 3 else "line-") + "-".join(key[1:])


def hocr_labels(path: Path, layout: dict) -> dict:
    root = ElementTree.parse(path).getroot()
    labels, sizes = {}, {}
    for element in root.iter():
        classes = element.attrib.get("class", "").split()
        if not {"ocr_header", "ocr_line"}.intersection(classes):
            continue
        fields = [field.split() for field in element.attrib.get("title", "").split(";")]
        values = {field[0]: field[1:] for field in fields if field}
        if len(values.get("bbox", [])) != 4:
            continue
        bbox = tuple(map(int, values["bbox"]))
        if "ocr_header" in classes:
            labels[bbox] = "heading"
        if len(values.get("x_size", [])) == 1:
            size = float(values["x_size"][0])
            if math.isfinite(size) and size > 0:
                sizes[bbox] = size

    # Tesseract commonly marks a typographic title as an ordinary line. Annotate
    # short, already segmented blocks with distinctly larger native line sizes.
    if len(sizes) >= 5:
        typical = median(sizes.values())
        blocks = defaultdict(list)
        for key, bbox in layout.items():
            if key[0] == 4:
                blocks[key[1:3]].append(tuple(bbox))
        for lines in blocks.values():
            if 1 <= len(lines) <= 3 and all(sizes.get(box, 0) >= 1.25 * typical for box in lines):
                for box in lines:
                    labels.setdefault(box, "heading_candidate")
    return labels


def python_backend(config: EngineConfig, image: Path, weights: Path, work: Path) -> dict:
    store = LocalStorage(work)
    store.write(
        "request.json",
        {"config": config.model_dump(mode="json"), "image": str(image), "weights": str(weights)},
    )
    environment = os.environ.copy()
    environment.update(
        PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        PYTHONIOENCODING="utf-8",
        PYTHONDONTWRITEBYTECODE="1",
    )
    process = subprocess.run(
        [sys.executable, "-m", "genealogy_ocr.engine_worker", str(work)],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=config.timeout_seconds,
        check=True,
    )
    payload = store.read("response.json")
    if "error" in payload:
        raise RuntimeError(payload["error"])
    payload["diagnostics"] = process.stderr[-4000:]
    return payload


def fragments_to_regions(payload: dict, width: int, height: int) -> tuple[list, list, list]:
    regions, observations, errors = [], [], []
    for order, fragment in enumerate(payload["fragments"]):
        region_id = f"fragment-{order:06d}"
        polygon, native_box = fragment.get("polygon"), fragment.get("bbox")
        confidence = fragment.get("confidence")
        if confidence is not None and not math.isfinite(float(confidence)):
            raise ValueError("Nonfinite native confidence")
        box = native_box
        if box is None and polygon is not None:
            xs, ys = zip(*polygon, strict=True)
            box = [min(xs), min(ys), max(xs), max(ys)]
        observation = {
            "fragment_id": region_id,
            "reading_order": order,
            "recognized_text": fragment["text"],
            "confidence": confidence,
            "native_bbox": native_box,
            "polygon": polygon,
            "region_id": None,
        }
        if fragment.get("parent_id"):
            observation["parent_id"] = fragment["parent_id"]
        if fragment.get("role"):
            observation["role"] = fragment["role"]
        if fragment.get("review_status"):
            observation["review_status"] = fragment["review_status"]
        if box is not None:
            x0, y0, x1, y1 = box
            bbox = [math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)]
            if 0 <= bbox[0] < bbox[2] <= width and 0 <= bbox[1] < bbox[3] <= height:
                regions.append(
                    {
                        "region_id": region_id,
                        "bbox": bbox,
                        "reading_order": order,
                        "recognized_text": fragment["text"],
                    }
                )
                observation["region_id"] = region_id
            else:
                errors.append(
                    {
                        "code": "invalid_native_geometry",
                        "region_id": region_id,
                        "message": "Native box cannot be represented in the benchmark coordinate space",
                    }
                )
        observations.append(observation)
    return regions, observations, errors


class ModelVersionMismatch(ValueError):
    """Local weights differ from the trusted catalog; do not load them."""


def run_ocr(
    sample: Sample,
    benchmark_root: Path,
    config: EngineConfig,
    weights_root: Path,
    *,
    expected_model_version: str | None = None,
    segment_lines: bool = False,
) -> Result:
    """One image/engine per call. All failures use the canonical Result, never fake OCR."""
    started = time.perf_counter()
    configuration = {
        "adapter": config.model_dump(mode="json"),
        "engine_version": "unavailable",
        "frame_index": 0,
        "order_policy": "native engine order; no column inference",
        "geometry_policy": "native bbox or floor/ceil polygon envelope; no invented boxes",
        "observations": [],
        "network": "local weights only",
        "implementation_sha256": digest_file(Path(__file__)),
    }
    version, regions, text, errors = "unavailable", [], None, []
    device_name = config.device
    LOGGER.info("OCR started engine=%s image_id=%s", config.engine, sample.image_id)
    try:
        # Revalidate even when a caller has mutated a Pydantic instance.
        sample = Sample.model_validate_json(sample.model_dump_json())
        image_path = safe_path(benchmark_root, sample.image.path)
        if image_path.stat().st_size > 536870912:
            raise ValueError("Input exceeds runtime safety limit of 512 MiB")
        if sample.image.width * sample.image.height > 80000000:
            raise ValueError("Input exceeds runtime safety limit of 80 million pixels")
        raw = image_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sample.image.sha256:
            raise ValueError("Input image SHA-256 does not match registered sample")
        if config.engine == "metric-htr" and sample.document_type not in {
            "metric_book",
            "revision_list",
        }:
            raise ValueError("Historical HTR profile requires a metrical book or revision list")
        weights, inventory = weight_inventory(config, weights_root)
        configuration["weights_sha256"] = inventory
        version = "sha256:" + digest_json(inventory)
        if expected_model_version is not None and version != expected_model_version:
            raise ModelVersionMismatch(f"Expected {expected_model_version}, got {version}")
        from PIL import Image

        with tempfile.TemporaryDirectory(prefix="devbridge-ocr-") as temporary:
            # Windows TEMP may use an 8.3 alias; canonicalize this trusted, newly created root.
            work = Path(temporary).resolve()
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in {"JPEG", "PNG", "TIFF", "WEBP", "BMP"}:
                    raise ValueError("Register a raster JPEG/PNG/TIFF/WebP/BMP, not an SVG fixture")
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("Select a single TIFF page using image_preparation before OCR")
                if image.size != (sample.image.width, sample.image.height):
                    raise ValueError("Decoded dimensions differ from benchmark sample")
                if image.mode not in {"RGB", "L", "1"}:
                    raise ValueError("Prepare an RGB8/grayscale raster before OCR")
                buffer = io.BytesIO()
                raster = image.convert("RGB")
                inverse = None
                if config.newspaper:
                    raster, inverse = prepare_raster(raster, config.newspaper)
                if config.layout:
                    raster, layout_inverse, preparation = prepare_layout_raster(
                        raster, config.layout
                    )
                    inverse = layout_inverse or inverse
                    configuration["layout_preparation"] = preparation
                raster.save(buffer, format="PNG")
            LocalStorage(work).write_bytes("input.png", buffer.getvalue())
            configuration["effective_input_sha256"] = digest_file(work / "input.png")
            configuration["input_conversion"] = "Pillow RGB8 PNG; EXIF orientation not applied"
            if config.newspaper and sample.document_type != "newspaper":
                raise ValueError("Newspaper profile requires a newspaper document")
            backend = tesseract if config.engine == "tesseract" else python_backend
            deadline = time.monotonic() + config.timeout_seconds

            def recognize_region(crop, *, psm):
                # Floating-point subtraction at an equal clock tick can
                # round one ULP above the configured timeout.
                remaining = min(config.timeout_seconds, deadline - time.monotonic())
                if remaining <= 0:
                    raise subprocess.TimeoutExpired([config.engine], config.timeout_seconds)
                options = {"timeout_seconds": remaining}
                if config.engine == "tesseract":
                    options["psm"] = psm
                region_config = config.model_copy(update=options)
                with tempfile.TemporaryDirectory(dir=work, prefix="crop-") as directory:
                    region_work = Path(directory).resolve()
                    buffer = io.BytesIO()
                    crop.save(buffer, format="PNG")
                    LocalStorage(region_work).write_bytes("input.png", buffer.getvalue())
                    return backend(region_config, region_work / "input.png", weights, region_work)

            if segment_lines and config.input_scope == "line":
                layout = detect_layout(raster, sample.document_type, config.layout)
                configuration["line_segmentation"] = layout.metadata()
                if layout.status != "ready":
                    raise LayoutUnavailable(layout.reason)
                payload = recognize_lines(
                    layout,
                    raster,
                    lambda crop: recognize_region(crop, psm=7),
                    config.device,
                    sample.document_type,
                )
            else:
                payload = backend(config, work / "input.png", weights, work)
            if not isinstance(payload.get("text"), str) or not isinstance(
                payload.get("fragments"), list
            ):
                raise ValueError("Malformed backend text/fragments response")
            if payload["device"] != config.device:
                raise ValueError("Backend device differs from explicitly configured device")
            device_name = payload["device"]
            if (
                sample.document_type == "newspaper"
                and config.input_scope == "page"
                and config.engine in {"tesseract", "rapidocr", "paddleocr", "easyocr"}
            ):
                payload = recognize_columns(
                    payload, raster, config.engine, lambda crop: recognize_region(crop, psm=4)
                )
            if (
                config.layout
                and not (segment_lines and config.input_scope == "line")
                and not payload.get("newspaper_areas")
            ):
                payload = attach_structure(
                    payload,
                    detect_layout(raster, sample.document_type, config.layout),
                    sample.document_type,
                    config.engine,
                )
            if inverse is not None:
                restore_geometry(payload, inverse, sample.image.width, sample.image.height)
                configuration["effective_to_original_affine"] = list(inverse)
                if configuration.get("line_segmentation") and payload.get("document_structure"):
                    configuration["line_segmentation"] = payload["document_structure"]
            configuration.update(
                {k: v for k, v in payload.items() if k not in {"text", "fragments"}}
            )
            regions, observations, errors = fragments_to_regions(
                payload, sample.image.width, sample.image.height
            )
            errors.extend(payload.get("errors", []))
            if config.newspaper and not payload["text"].strip():
                errors.append(
                    {"code": "empty_newspaper_ocr", "message": "No newspaper text detected"}
                )
            configuration["observations"] = observations
            text = payload["text"]
        status = "partial" if errors else "success"
    except Exception as exc:
        # Engine/framework failures are data, not a reason to stop other engines or pages.
        status, text, regions = "failed", None, []
        code = (
            "MODEL_VERSION_MISMATCH"
            if isinstance(exc, ModelVersionMismatch)
            else "timeout"
            if isinstance(exc, subprocess.TimeoutExpired)
            else type(exc).__name__
        )
        errors = [{"code": code, "message": str(exc)[:4000], "region_id": None}]
        diagnostics = getattr(exc, "stderr", None)
        if diagnostics:
            configuration["diagnostics"] = (
                diagnostics.decode("utf-8", errors="replace")
                if isinstance(diagnostics, bytes)
                else diagnostics
            )[-4000:]
        LOGGER.warning(
            "OCR failed engine=%s image_id=%s code=%s", config.engine, sample.image_id, code
        )
    result = Result(
        schema_version="1.0",
        engine=config.engine,
        model_id=config.model_id,
        model_version=version,
        image_id=sample.image_id,
        image_sha256=sample.image.sha256,
        synthetic=sample.synthetic,
        recognized_text=text,
        regions=regions,
        runtime={"seconds": time.perf_counter() - started, "includes_model_loading": True},
        device={"kind": "cpu" if config.device == "cpu" else "cuda", "name": device_name},
        configuration=configuration,
        status=status,
        errors=errors,
    )
    validate_result(result, sample)
    LOGGER.info(
        "OCR finished engine=%s image_id=%s status=%s seconds=%.3f",
        config.engine,
        sample.image_id,
        status,
        result.runtime.seconds,
    )
    return result
