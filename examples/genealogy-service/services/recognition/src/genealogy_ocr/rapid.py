"""Local RapidOCR text detection and Cyrillic recognition via ONNX Runtime CPU."""

import importlib.metadata
from pathlib import Path

from genealogy_ocr.local import safe_path

DETECTOR = "det.onnx"
RECOGNIZER = "rec.onnx"
CONFIDENCE_SCALE = "RapidOCR native score 0..1; not calibrated against other engines"


def recognize(config: dict, image: str, weights: Path, _work: Path) -> dict:
    models = {
        stage: safe_path(weights, name) for stage, name in (("Det", DETECTOR), ("Rec", RECOGNIZER))
    }
    for model in models.values():
        if not model.is_file():
            raise FileNotFoundError(f"Missing local ONNX file: {model.name}")

    from rapidocr import EngineType, RapidOCR

    engine = RapidOCR(
        params={
            "Global.use_cls": False,
            "Global.text_score": 0.0,
            "Det.engine_type": EngineType.ONNXRUNTIME,
            "Det.model_path": str(models["Det"]),
            "Rec.engine_type": EngineType.ONNXRUNTIME,
            "Rec.model_path": str(models["Rec"]),
            "Rec.rec_img_shape": [3, 48, 640],
            "Rec.rec_batch_num": config["batch_size"],
            "EngineConfig.onnxruntime.use_cuda": False,
            "EngineConfig.onnxruntime.use_dml": False,
        }
    )
    output = engine(image, use_det=True, use_cls=False, use_rec=True)
    fragments = []
    if output.txts is not None:
        boxes = output.boxes if output.boxes is not None else [None] * len(output.txts)
        scores = output.scores if output.scores is not None else [None] * len(output.txts)
        for text, polygon, score in zip(output.txts, boxes, scores, strict=True):
            fragments.append(
                {
                    "text": text,
                    "polygon": polygon.tolist() if hasattr(polygon, "tolist") else polygon,
                    "confidence": None if score is None else float(score),
                }
            )
    return {
        "text": "\n".join(fragment["text"] for fragment in fragments),
        "fragments": fragments,
        "engine_version": importlib.metadata.version("rapidocr"),
        "runtime_versions": {"onnxruntime": importlib.metadata.version("onnxruntime")},
        "device": "cpu",
        "confidence_scale": CONFIDENCE_SCALE,
    }
