"""Per-GPU OCR worker. One persistent model and serialized inference per engine."""

import io
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

ROOT = Path(os.environ["ISTOKI_MODELS_ROOT"])
ENGINE = os.environ["OCR_ENGINE"]
if ENGINE not in ("manuscript", "crnn", "kansallis"):
    raise RuntimeError("Invalid OCR_ENGINE")
Image.MAX_IMAGE_PIXELS = 40_000_000
LOCK = threading.Lock()
MODEL = None
PROCESSOR = None


def load_model():
    global MODEL, PROCESSOR
    if ENGINE == "manuscript":
        import onnxruntime as ort
        from manuscript import Pipeline
        from manuscript.detectors import EAST
        from manuscript.recognizers import TRBA

        if "CUDAExecutionProvider" not in ort.get_available_providers():
            raise RuntimeError("ONNX CUDA provider missing")
        MODEL = Pipeline(detector=EAST(device="cuda"), recognizer=TRBA(device="cuda"))
    elif ENGINE == "crnn":
        import torch

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA missing")
        sys.path.insert(0, str(ROOT / "polyscriptor"))
        from inference_pylaia_native import PyLaiaInference

        d = ROOT / "crnn-ctc-russian"
        MODEL = PyLaiaInference(
            checkpoint_path=str(d / "best_model.pt"), syms_path=str(d / "symbols.txt")
        )
        if next(MODEL.model.parameters()).device.type != "cuda":
            raise RuntimeError("CRNN not placed on GPU")
    else:
        import torch
        from transformers import (
            AutoImageProcessor,
            AutoTokenizer,
            TrOCRProcessor,
            VisionEncoderDecoderModel,
        )

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA missing")
        d = str(ROOT / "kansallisarkisto")
        image_processor = AutoImageProcessor.from_pretrained(
            d, local_files_only=True, use_fast=False
        )
        tokenizer = AutoTokenizer.from_pretrained(d, local_files_only=True)

        class CustomProcessor(TrOCRProcessor):
            def __init__(self, image_processor, tokenizer):
                self.image_processor = image_processor
                self.tokenizer = tokenizer
                self.current_processor = image_processor
                self.chat_template = None

        PROCESSOR = CustomProcessor(image_processor, tokenizer)
        MODEL = (
            VisionEncoderDecoderModel.from_pretrained(d, local_files_only=True).to("cuda").eval()
        )


@asynccontextmanager
async def lifespan(app):
    load_model()
    yield


app = FastAPI(
    title=f"Istoki OCR {ENGINE}", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)


@app.get("/health")
def health():
    return {"status": "ready", "engine": ENGINE}


def infer(image):
    if ENGINE == "manuscript":
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
            image.save(tmp.name, format="PNG")
            predicted = MODEL.predict(tmp.name)
            return MODEL.get_text(predicted["page"])
    if ENGINE == "crnn":
        prediction = MODEL.transcribe(image)
        return prediction[0] if isinstance(prediction, tuple) else prediction
    import torch

    pixels = PROCESSOR(image, return_tensors="pt").pixel_values.to("cuda")
    with torch.inference_mode():
        tokens = MODEL.generate(pixels, max_new_tokens=128, num_beams=1)
    return PROCESSOR.batch_decode(tokens, skip_special_tokens=True)[0]


@app.post("/ocr")
async def ocr(file: UploadFile = File(...)):
    if file.content_type not in {
        "image/jpeg",
        "image/png",
        "image/tiff",
        "image/webp",
        "image/bmp",
        "application/octet-stream",
    }:
        raise HTTPException(415, "Unsupported input type")
    raw = await file.read(20 * 1024 * 1024 + 1)
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "Document too large")
    try:
        with Image.open(io.BytesIO(raw)) as original:
            original.verify()
        with Image.open(io.BytesIO(raw)) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.load()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "Invalid image") from exc
    try:
        with LOCK:
            text = infer(image)
        if not isinstance(text, str):
            raise TypeError("OCR result is not text")
    except Exception as exc:
        raise HTTPException(503, "OCR inference failure: " + type(exc).__name__) from exc
    return {
        "engine": ENGINE,
        "scope": "page" if ENGINE == "manuscript" else "line",
        "model_version": "gpu-node-unversioned",
        "text": text,
    }
