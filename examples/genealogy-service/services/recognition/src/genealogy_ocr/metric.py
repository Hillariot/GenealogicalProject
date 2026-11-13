"""Metrical-book pilot: RapidOCR detection and upstream Polyscriptor line HTR."""

import hashlib
import importlib.metadata
import math
import os
import sys
from pathlib import Path
from types import ModuleType

from genealogy_ocr.data import digest_file
from genealogy_ocr.local import safe_path
from genealogy_ocr.rapid import DETECTOR

UPSTREAM = "inference_pylaia_native.py"
UPSTREAM_BASE = "htr_engine_base.py"
UPSTREAM_BASE_SHA256 = "53400c6e6dd3f065f549384ad3a31df6e31932a2ed272582e10f8b504e40d56e"
UPSTREAM_SHA256 = "7741242bffe248145f57c58533da706812caaf7b86be8455f61348efd283c5a1"
CHECKPOINT = "best_model.pt"
CHECKPOINT_SHA256 = "74482bd0eb8e33b25a197d0452559b888809dd0ae4e014274301a513f553dd32"
SYMBOLS = "symbols.txt"
WEIGHT_FILES = (DETECTOR, CHECKPOINT, SYMBOLS, UPSTREAM, UPSTREAM_BASE)
CONFIDENCE_SCALE = "Polyscriptor native CTC score 0..1; not calibrated"
REVIEW_THRESHOLD = 0.8


def load_upstream(weights, filename, name, expected_sha256):
    path = safe_path(weights, filename)
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != expected_sha256:
        raise ValueError(f"Polyscriptor module differs from the supported revision: {filename}")
    module = ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


def load_recognizer(weights):
    checkpoint = safe_path(weights, CHECKPOINT)
    if digest_file(checkpoint) != CHECKPOINT_SHA256:
        raise ValueError("CRNN checkpoint differs from the supported revision")
    # The upstream loader requests pickle mode. PyTorch overrides it in this
    # dedicated worker, so a checkpoint requiring unsafe globals is rejected.
    os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"
    os.environ.pop("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD", None)
    os.environ.pop("POLYSCRIPTOR_PROFILE", None)
    load_upstream(weights, UPSTREAM_BASE, "htr_engine_base", UPSTREAM_BASE_SHA256)
    module = load_upstream(weights, UPSTREAM, "polyscriptor_metric_inference", UPSTREAM_SHA256)
    return module.PyLaiaInference(
        checkpoint_path=str(checkpoint),
        syms_path=str(safe_path(weights, SYMBOLS)),
        device="cpu",
    )


def transcribe_regions(raster, polygons, reader):
    fragments, errors = [], []
    for index, polygon in enumerate(polygons):
        xs, ys = zip(*polygon, strict=True)
        bbox = (
            max(0, math.floor(min(xs))),
            max(0, math.floor(min(ys))),
            min(raster.width, math.ceil(max(xs))),
            min(raster.height, math.ceil(max(ys))),
        )
        text, score = "", None
        reason = None
        if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
            reason = "invalid_native_geometry"
            bbox = None
        else:
            try:
                text, score = reader.transcribe(raster.crop(bbox))
                if not isinstance(text, str) or not math.isfinite(score) or not 0 <= score <= 1:
                    raise ValueError("Invalid line recognition output")
                score = float(score)
                if not text.strip():
                    reason = "metric_line_unrecognized"
                elif score < REVIEW_THRESHOLD:
                    reason = "metric_line_review"
            except (OSError, RuntimeError, TypeError, ValueError):
                text, score = "", None
                reason = "metric_line_unrecognized"
        fragments.append(
            {
                "text": text,
                "bbox": bbox and list(bbox),
                "confidence": score,
                "polygon": polygon if bbox else None,
            }
        )
        if reason:
            errors.append(
                {
                    "code": reason,
                    "message": "Review the detected area against the original",
                    "region_id": f"fragment-{index:06d}",
                }
            )
    return fragments, errors


def recognize(config: dict, image: str, weights: Path, _work: Path) -> dict:
    from PIL import Image
    from rapidocr import EngineType, RapidOCR

    detector = RapidOCR(
        params={
            "Det.engine_type": EngineType.ONNXRUNTIME,
            "Det.model_path": str(safe_path(weights, DETECTOR)),
            "EngineConfig.onnxruntime.use_cuda": False,
            "EngineConfig.onnxruntime.use_dml": False,
        }
    )
    detected = detector(image, use_det=True, use_rec=False, use_cls=False)
    if detected.boxes is None or not len(detected.boxes):
        fragments, errors = (
            [],
            [{"code": "metric_no_lines", "message": "No text areas detected; review the original"}],
        )
    else:
        import torch

        torch.set_num_threads(2)
        reader = load_recognizer(weights)
        with Image.open(image) as raster:
            fragments, errors = transcribe_regions(raster, detected.boxes.tolist(), reader)
    return {
        "text": "\n".join(fragment["text"] for fragment in fragments),
        "fragments": fragments,
        "errors": errors,
        "engine_version": "polyscriptor@7bec26e626130fe0e53d442b028ecc337ce09eb2",
        "runtime_versions": {
            name: importlib.metadata.version(name)
            for name in ("rapidocr", "onnxruntime", "torch", "torchvision")
        },
        "device": "cpu",
        "confidence_scale": CONFIDENCE_SCALE,
        "order_policy": "detector order; verify reading order and table cells against original",
        "review_threshold": REVIEW_THRESHOLD,
        "quality_note": "Pilot transcription; verify against the original, including undetected areas.",
    }
