"""Isolated official Python APIs. No optional engine is imported at module import."""

import importlib.metadata
import json
import socket
import sys
from pathlib import Path

from genealogy_ocr.local import LocalStorage


def no_network(*args, **kwargs):
    raise RuntimeError("Network is disabled in the OCR worker; prepare local weights explicitly")


def plain(value):
    return value.tolist() if hasattr(value, "tolist") else value


def easyocr(config: dict, image: str, weights: Path, work: Path) -> dict:
    import easyocr as library
    import torch

    device = config["device"]
    if device != "cpu":
        index = int(device.split(":")[1])
        if not torch.cuda.is_available() or index >= torch.cuda.device_count():
            raise RuntimeError(f"Requested GPU is unavailable: {device}")
    reader = library.Reader(
        ["ru"],
        gpu=False if device == "cpu" else device,
        model_storage_directory=str(weights),
        user_network_directory=str(work / "user_network"),
        detect_network="craft",
        recog_network="cyrillic_g2",
        download_enabled=False,
        quantize=False,
        cudnn_benchmark=False,
        verbose=False,
    )
    records = reader.readtext(
        image,
        detail=1,
        paragraph=False,
        decoder=config["decoder"],
        batch_size=config["batch_size"],
        workers=0,
    )
    fragments = []
    for record in records:
        if len(record) not in {2, 3}:
            raise ValueError("Unexpected EasyOCR detail=1 result")
        polygon, text = record[:2]
        if not isinstance(text, str):
            raise ValueError("EasyOCR returned a non-string text fragment")
        fragments.append(
            {
                "text": text,
                "polygon": plain(polygon),
                "bbox": None,
                "confidence": None if len(record) == 2 or record[2] is None else float(record[2]),
            }
        )
    return {
        "text": "\n".join(f["text"] for f in fragments),
        "fragments": fragments,
        "engine_version": importlib.metadata.version("easyocr"),
        "device": device,
        "confidence_scale": "EasyOCR native 0..1; not calibrated against other engines",
        "runtime_versions": {"torch": torch.__version__},
    }


def paddleocr(config: dict, image: str, weights: Path, work: Path) -> dict:
    import paddle
    from paddleocr import PaddleOCR

    device = config["device"]
    if device != "cpu":
        index = int(device.split(":")[1])
        if not paddle.is_compiled_with_cuda() or index >= paddle.device.cuda.device_count():
            raise RuntimeError(f"Requested GPU is unavailable: {device}")
    pipeline = PaddleOCR(
        ocr_version="PP-OCRv5",
        lang="ru",
        text_detection_model_name="PP-OCRv5_mobile_det",
        text_detection_model_dir=str(weights / "detector"),
        text_recognition_model_name="cyrillic_PP-OCRv5_mobile_rec",
        text_recognition_model_dir=str(weights / "recognizer"),
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        text_recognition_batch_size=config["batch_size"],
        text_rec_score_thresh=0.0,
        device="cpu" if device == "cpu" else device.replace("cuda:", "gpu:"),
    )
    results = list(pipeline.predict(input=image))
    if len(results) > 1:
        raise ValueError("Expected one PaddleOCR page per single-frame input")
    fragments = []
    if results:
        data = results[0].json
        data = json.loads(data) if isinstance(data, str) else data
        data = data.get("res", data)
        texts = data["rec_texts"]
        scores, polygons, boxes = (
            plain(data.get(k)) for k in ["rec_scores", "rec_polys", "rec_boxes"]
        )
        for values in [scores, polygons, boxes]:
            if values is not None and len(values) != len(texts):
                raise ValueError("Misaligned PaddleOCR texts/scores/geometry arrays")
        for index, text in enumerate(texts):
            if not isinstance(text, str):
                raise ValueError("PaddleOCR returned a non-string text fragment")
            fragments.append(
                {
                    "text": text,
                    "polygon": None if polygons is None else polygons[index],
                    "bbox": None if boxes is None else boxes[index],
                    "confidence": None
                    if scores is None or scores[index] is None
                    else float(scores[index]),
                }
            )
    return {
        "text": "\n".join(f["text"] for f in fragments),
        "fragments": fragments,
        "engine_version": importlib.metadata.version("paddleocr"),
        "device": device,
        "confidence_scale": "PaddleOCR native rec_score 0..1; not calibrated against other engines",
        "runtime_versions": {"paddle": paddle.__version__},
    }


def main() -> int:
    store = LocalStorage(Path(sys.argv[1]))
    # Applied before importing frameworks; local paths and disabled optional modules also prevent downloads.
    socket.create_connection = no_network
    socket.socket.connect = no_network
    socket.socket.connect_ex = no_network
    request = store.read("request.json")
    try:
        config = request["config"]
        engine = config["engine"]
        if engine == "rapidocr":
            from genealogy_ocr.rapid import recognize as function
        elif engine == "metric-htr":
            from genealogy_ocr.metric import recognize as function
        elif engine in {"trocr-ru", "qwen3-vl-2b"}:
            from genealogy_ocr.generative import recognize as function
        else:
            function = {"easyocr": easyocr, "paddleocr": paddleocr}[engine]
        response = function(config, request["image"], Path(request["weights"]), store.root)
    except Exception as exc:
        response = {"error": f"{type(exc).__name__}: {exc}"}
    store.write("response.json", response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
