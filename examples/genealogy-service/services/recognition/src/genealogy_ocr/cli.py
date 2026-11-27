"""Run an installed OCR component against explicitly supplied local images and profiles."""

import argparse
import json
from pathlib import Path

from genealogy_ocr.api import DocumentOutcome, DocumentRequest, OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.local import LocalStorage
from genealogy_ocr.storage import LocalRecognitionStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--image-root", type=Path, required=True)
    parser.add_argument("--weights-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New immutable run directory")
    parser.add_argument("--document", action="store_true")
    parser.add_argument(
        "--segment-lines",
        action="store_true",
        help="Send ordered line crops to line-scope profiles. Page profiles work as before.",
    )
    parser.add_argument(
        "--normalized",
        action="store_true",
        help="Also write OCR-01 document output to ocr-result.json",
    )
    args = parser.parse_args()
    try:
        catalog = {
            k: Profile.model_validate(v)
            for k, v in json.loads(args.catalog.read_text(encoding="utf-8")).items()
        }
        model = DocumentRequest if args.document else PageRequest
        request = model.model_validate_json(args.request.read_text(encoding="utf-8"))
        service = OCRService(
            args.image_root, args.weights_root, catalog, segment_lines=args.segment_lines
        )
        # Reserve output before inference; a failed run never overwrites a prior result.
        output = args.output.absolute()
        output.mkdir(parents=True, exist_ok=False)
        if args.document:
            result = service.recognize_document(request)
            for page in result.pages:
                LocalRecognitionStore(output / "pages").save(page)
        else:
            result = service.recognize_page(request)
            LocalRecognitionStore(output / "pages").save(result)
        output_store = LocalStorage(output)
        output_store.write("result.json", result.model_dump(mode="json"))
        if args.normalized:
            document = (
                result
                if isinstance(result, DocumentOutcome)
                else DocumentOutcome(
                    document_id=result.source.ids.document_id, status=result.status, pages=[result]
                )
            )
            output_store.write("ocr-result.json", document.to_ocr_result().model_dump(mode="json"))
        print(json.dumps({"status": result.status, "output": str(output)}, ensure_ascii=False))
        return 0 if result.status == "completed" else 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"OCR input/configuration error: {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
