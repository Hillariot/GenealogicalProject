"""Bounded PDF rasterization in a disposable process; reuse original storage and OCR."""

import json
import logging
import math
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from genealogy_api.file_storage import PDF
from genealogy_api.service_errors import ServiceError

logger = logging.getLogger(__name__)
INVALID = "Файл повреждён или не является корректным PDF"
PASSWORD = "PDF защищён паролем. Сохраните копию без защиты и загрузите её"
LIMIT = "PDF превышает лимит страниц или разрешения. Разделите его на несколько файлов"
TIMEOUT = "Подготовка PDF заняла слишком много времени. Разделите его на несколько файлов"


def stage_pdf(source, storage, settings):
    staged = []
    try:
        with TemporaryDirectory(prefix="istoki-pdf-") as temporary:
            root = Path(temporary)
            path = root / "input.pdf"
            size = 0
            with path.open("xb") as target:
                path.chmod(0o600)
                while chunk := source.read(65536):
                    size += len(chunk)
                    if size > settings.max_upload_bytes:
                        raise ServiceError(413, "Файл превышает допустимый размер")
                    target.write(chunk)
            if not size:
                raise ServiceError(415, "Файл пустой")
            limits = [
                settings.max_pdf_pages,
                settings.max_image_pixels,
                settings.max_image_dimension,
                settings.max_pdf_total_pixels,
                settings.pdf_render_dpi,
            ]
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "genealogy_api.pdf_upload",
                        str(root),
                        *map(str, limits),
                    ],
                    shell=False,
                    timeout=settings.pdf_render_timeout_seconds,
                    capture_output=True,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                logger.warning("PDF rendering deadline exceeded")
                raise ServiceError(422, TIMEOUT) from exc
            if result.returncode:
                logger.warning("PDF renderer failed: exit=%s", result.returncode)
                raise ServiceError(503, "PDF preparation temporarily unavailable")
            outcome = json.loads(result.stdout)
            if "error" in outcome:
                message = {"invalid": INVALID, "password": PASSWORD, "limit": LIMIT}.get(
                    outcome["error"], INVALID
                )
                raise ServiceError(413 if outcome["error"] == "limit" else 422, message)
            count = outcome["pages"]
            if not 1 <= count <= settings.max_pdf_pages:
                raise ServiceError(422, INVALID)
            with path.open("rb") as stream:
                original = storage.stage(stream, text_mime=PDF)
            staged.append(original)
            for index in range(count):
                with (root / f"{index}.png").open("rb") as stream:
                    staged.append(storage.stage(stream))
            return original, staged[1:]
    except BaseException:
        for item in staged:
            try:
                storage.discard(item)
            except Exception:
                logger.exception("PDF staging cleanup incomplete; pending intent retained")
        raise


def render(root, max_pages, max_pixels, max_dimension, max_total, dpi):
    import pypdfium2 as pdfium

    path = root / "input.pdf"
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            return {"error": "invalid"}
    try:
        with pdfium.PdfDocument(path) as document:
            if pdfium.raw.FPDF_GetSecurityHandlerRevision(document) >= 0:
                return {"error": "password"}
            if not 1 <= len(document) <= max_pages:
                return {"error": "limit"}
            total = 0
            # Validate every page before allocating bitmaps. Do not silently downsample.
            for index in range(len(document)):
                with closing(document[index]) as page:
                    width, height = (math.ceil(v * dpi / 72) for v in page.get_size())
                    total += width * height
                    if (
                        min(width, height) < 1
                        or max(width, height) > max_dimension
                        or width * height > max_pixels
                        or total > max_total
                    ):
                        return {"error": "limit"}
            output_bytes = 0
            for index in range(len(document)):
                with (
                    closing(document[index]) as page,
                    closing(page.render(scale=dpi / 72)) as bitmap,
                ):
                    with bitmap.to_pil() as image:
                        output = root / f"{index}.png"
                        image.save(output, format="PNG")
                        output.chmod(0o600)
                        output_bytes += output.stat().st_size
                        if output_bytes > max_total * 4:
                            return {"error": "limit"}
            return {"pages": len(document)}
    except pdfium.PdfiumError as exc:
        # PDFium exposes FPDF_ERR_PASSWORD as 4.
        return {"error": "password" if exc.err_code == 4 else "invalid"}
    except (ValueError, OverflowError, MemoryError):
        return {"error": "invalid"}


if __name__ == "__main__":
    print(json.dumps(render(Path(sys.argv[1]), *map(int, sys.argv[2:]))))
