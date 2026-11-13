# genealogy-ocr

Standalone Python 3.12+ OCR adapters. The runtime imports no DevBridge, tests, experiments,
FastAPI or database package. It does not install/download model weights or train models.
The existing stub.py remains a contract demonstration and is not in the distribution.

## Installation

From repository root:

```powershell
python -m venv .verification/ocr-env
.\.verification\ocr-env\Scripts\python.exe -m pip install ./examples/genealogy-service/services/recognition
.\.verification\ocr-env\Scripts\python.exe -m genealogy_ocr --help
```

Mandatory dependencies: Pydantic 2, Pillow 13, PyYAML 6. These match the Backend Pillow range.
Optional extras install only a selected family: `.[paddle]`, `.[easyocr]`, `.[generative]` from this
package directory. CPU/CUDA framework selection and locally provisioned weights are explicit
operator decisions. Real optional model runtimes have not been validated in this environment;
use separate venvs/processes for incompatible framework/CUDA combinations. No hidden CPU/GPU fallback.
Tesseract needs the separate executable (5.x adapter) and local rus.traineddata.
Installing the Python package alone does not supply that executable or weights.

The Pillow <13 experiment requirement was aligned to >=13,<14. Lightweight package/tests run on
Pillow 13; compatibility of real TrOCR/Qwen/Transformers inference still needs validation.

## Page or document API

```python
from pathlib import Path
from genealogy_ocr.api import OCRService, PageRequest, DocumentRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.storage import LocalRecognitionStore
import json

# A trusted server-side catalog; clients never choose binary/weights paths.
pkg = Path("examples/genealogy-service/services/recognition")
catalog = {
    k: Profile.model_validate(v)
    for k, v in json.loads(
        (pkg / "profiles/pilot_catalog.json").read_text(encoding="utf-8")
    ).items()
}
service = OCRService(image_root=Path("."), weights_root=Path("LOCAL_WEIGHTS_ROOT"), catalog=catalog)
request = PageRequest.model_validate_json(
    (pkg / "examples/page.request.json").read_text(encoding="utf-8")
)
outcome = service.recognize_page(request)
LocalRecognitionStore(Path("NEW_LOCAL_RESULTS_ROOT")).save(outcome)
# For multiple pages: each page has a distinct processing_id, page_id and page_number.
document = DocumentRequest(document_id=request.source_ids.document_id, pages=[request])
document_outcome = service.recognize_document(document)
```

The example binds the actual repository newspaper_01.jpg bytes and dimensions. Its legacy IDs
identify that local example only; a Backend adapter must supply actual database-owned IDs and
source ownership. No benchmark Sample JSON or reference transcription is required for this API.
PageRequest v1.0 and PageOutcome v1.0 preserve the actual request. Result v1.0 and the legacy
RecognitionRequest/RecognitionOutcome 0.1-experimental remain compatible with existing experiments.

Page inputs contain source/document/page IDs, image ID, relative image path, SHA-256, dimensions,
document type, page number, source description, script/orthography and an explicit model alias.
Source/document/page IDs accept the shared contract's pattern. The processing/image aliases retain
the legacy safe Identifier (letter first, letters/digits/_/-, <=64 chars); generated Backend id_ IDs
fit it. Arbitrary imported IDs may require explicit alias mapping, never silent renaming.

## Provider-neutral output

`document_outcome.to_ocr_result(image_refs={page_id: original_ref})` returns an
`OCRDocumentResult` with pages sorted by page number, text, layout, provider versions and errors.
The optional image reference is supplied by the caller from the original storage. Use
`outcome.to_ocr_page_result(image_ref=original_ref)` for an individual page. Both methods also
work with saved outcomes. See [OCR-01 audit and contract](OCR-01-report.md) for field semantics.

## CLI

From repository root, after preparing the selected executable and local weights:

```powershell
python -m genealogy_ocr --request examples/genealogy-service/services/recognition/examples/page.request.json --catalog examples/genealogy-service/services/recognition/profiles/pilot_catalog.json --image-root . --weights-root LOCAL_WEIGHTS_ROOT --output NEW_RUN_DIRECTORY
# Same options plus --document for a DocumentRequest JSON.
```

Commands also work outside checkout with absolute paths and an installed wheel; the runtime does
not change cwd to a repository. Exit 0 means completed execution, 2 means failed/partial OCR, 1 means
input/configuration/I/O error. A new output directory is reserved, per-page outcomes are stored
under pages/PROCESSING_ID/outcome.json, and result.json contains the page or aggregate result.
Existing directories/results are never overwritten. A failed/interrupted write may leave a reserved
directory for explicit reconciliation; the runtime does not silently delete or reuse it.

Use LocalRecognitionStore.add_correction(TextCorrection(...)) to add a separate correction with
exact attempt ID and based_on_result_sha256. It never rewrites the original result. editor_id is
attribution only, not authentication. There is no correction HTTP API or Backend integration here.

## Engines and source safety

- Tesseract rus: CPU; explicit executable/psm; native TXT/TSV and confidence.
- PaddleOCR: local v5 mobile detector + Cyrillic recognizer; explicit CPU/CUDA.
- EasyOCR: local CRAFT/cyrillic_g2, downloads disabled.
- TrOCR RU: experimental; registered single-line input only, no page segmentation implemented.
- Qwen3-VL-2B: experimental; local safetensors, strict transcription protocol, pixel/token limits.

JPEG/PNG/single-frame TIFF are checked by actual SHA-256 and dimensions. Adapters expect RGB/L/1;
RGBA, palette, CMYK and unusual TIFF modes require an explicit recorded derivative/preparation step.
Original files are read only. The adapter's temporary RGB PNG does not replace the original;
effective_input_sha256 records it. No EXIF transpose or ICC conversion is implicit.
Runtime guardrails reject source files above 512 MiB / 80 million declared pixels before reading;
a smaller limit should be enforced by the caller as in A-01.3. Pillow validates decoded dimensions.
User-supplied relative paths reject traversal, symlinks/junctions and drive-qualified paths.

Results retain text, regions, native observations, model IDs/version hashes, parameters, timing,
status and errors. No fabricated text, confidence or boxes are emitted on failure. Success is an
execution status; quality_status remains NOT_ASSESSED without an independent quality assessment.
A document is completed only if all page outcomes complete, failed if all fail, otherwise partial.
Technical fallback is explicit, at most once; partial or low confidence does not trigger it.

## Experiments and Backend boundary

Old imports under experiments/ocr_adapters and experiments/recognition_interface are compatibility
facades. tests/ocr_benchmark reexports the same model objects; benchmark scoring, reference review,
image preparation and runner remain research tools with their own optional dependencies.

Backend integration A-01.5 must still implement: source ownership, async/process supervision and
cancellation, persistent artifact publication, fencing, idempotency, per-page/job-attempt mapping,
safe public diagnostics and a timeout budget for all pages/fallbacks. Synchronous methods here
must not block the API/Worker heartbeat loop. Model attempts are not PostgreSQL job attempts.
This store is an optional local OCR result store, not a second system of original document storage.
No queue, Worker, PostgreSQL, authorization or C algorithm is added by this package.

See root B-01-B-02-report.md and docs/ocr/b02/evidence.json for actual verification and limitations.

## Verified real execution

Tesseract v5.5.3.20260724 with rus from tessdata_fast 4.1.0 was actually invoked through an
installed wheel in a clean venv on all five existing newspaper JPEGs. All five calls completed;
source hashes stayed unchanged. Raw results and request/config files are under docs/ocr/b02/real
and docs/ocr/b02/requests. This validates the Tesseract binding, not its accuracy or other engines.
Official real CER/WER remains NOT_EVALUATED: no canonical verified real references are available.
Metric books, revision lists and handwritten historical inputs still need real datasets and tests.
The locally extracted runtime and 3.9 MB Russian weights stay in ignored .verification; none are
bundled with this package. Large model weights were not downloaded.
