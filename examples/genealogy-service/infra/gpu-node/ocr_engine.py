"""Per-GPU OCR worker. One persistent model and serialized inference per engine."""

import io
import logging
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

LOGGER = logging.getLogger(__name__)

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
        detector = EAST(weights="east_50_g1", device="cuda", target_size=768)
        recognizer = TRBA(weights="trba_base_g1", device="cuda", batch_size=8)
        # Both ONNX models are lazy by default; preload them during service startup.
        # Fail startup instead of reporting healthy while silently using CPU.
        detector._initialize_session()
        recognizer._initialize_session()
        for component in (detector, recognizer):
            if "CUDAExecutionProvider" not in component.onnx_session.get_providers():
                raise RuntimeError("Manuscript OCR did not initialize on CUDA")
        MODEL = Pipeline(detector=detector, recognizer=recognizer)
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
        predicted = MODEL.predict(image)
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
    raw = await file.read(32 * 1024 * 1024 + 1)
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "Document exceeds 32 MiB")
    try:
        with Image.open(io.BytesIO(raw)) as original:
            original.verify()
        with Image.open(io.BytesIO(raw)) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.load()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "Invalid image") from exc

    def run_inference():
        with LOCK:
            return infer(image)

    try:
        text = await run_in_threadpool(run_inference)
        if not isinstance(text, str):
            raise TypeError("OCR result is not text")
        if ENGINE == "crnn" and not text.strip():
            raise RuntimeError("CRNN returned an empty transcription")
    except Exception as exc:
        LOGGER.exception("OCR inference failed engine=%s", ENGINE)
        raise HTTPException(503, "OCR inference failed") from exc
    return {
        "engine": ENGINE,
        "scope": "page" if ENGINE == "manuscript" else "line",
        "model_version": "gpu-node-unversioned",
        "text": text,
    }
