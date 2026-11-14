"""Run the OCR-05 pilot against locally staged, byte-identical original scans."""

import argparse
import json
from pathlib import Path

from genealogy_ocr.api import OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Sample, digest_file
from genealogy_ocr.local import LocalStorage, safe_path
from PIL import Image

HERE = Path(__file__).resolve().parent
PROFILE = "metric-book-cpu"


def run(dataset: Path, weights: Path, output: Path) -> bool:
    dataset = dataset.resolve()
    manifest = json.loads((HERE / "ocr-05-sources.json").read_text(encoding="utf-8"))
    profile = json.loads((HERE.parent / "profiles/ocr-05-metric.json").read_text(encoding="utf-8"))
    service = OCRService(dataset, weights, {PROFILE: Profile.model_validate(profile[PROFILE])})
    output = output.absolute().resolve()
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    complete = True
    for entry in manifest:
        image_id = entry["id"]
        path = safe_path(dataset, entry["path"])
        if digest_file(path) != entry["sha256"]:
            raise ValueError(f"Original scan checksum differs for {image_id}")
        with Image.open(path) as image:
            width, height = image.size
        sample = Sample.model_validate(
            {
                "schema_version": "1.0",
                "image_id": image_id,
                "document_id": image_id,
                "document_type": "metric_book",
                "synthetic": False,
                "page_number": 1,
                "image": {
                    "path": entry["path"],
                    "sha256": entry["sha256"],
                    "width": width,
                    "height": height,
                },
                "source": entry["source"],
                "language": "ru",
                "script": entry["script"],
                "orthography": "prereform",
                "quality": {"assessment": "unknown"},
                "transcript": {"status": "missing_reference", "original_text": None},
            }
        )
        sample_path = f"samples/metric_book/{image_id}.json"
        request = PageRequest.model_validate(
            {
                "processing_id": f"run-{image_id}",
                "image_id": sample.image_id,
                "image": sample.image,
                "document_type": sample.document_type,
                "page_number": sample.page_number,
                "source": sample.source,
                "script": sample.script,
                "orthography": sample.orthography,
                "source_ids": {
                    "source_id": image_id,
                    "document_id": image_id,
                    "page_id": f"{image_id}-p1",
                },
                "model": PROFILE,
            }
        )
        outcome = service.recognize_page(request)
        result = outcome.attempts[-1].result
        page = outcome.to_ocr_page_result(image_ref=entry["original_uri"])
        raw = result.model_dump(mode="json")
        if result.status != "failed":
            raw["configuration"].pop("diagnostics", None)
        store.write(sample_path, sample.model_dump(mode="json"))
        store.write(f"results/{image_id}.json", raw)
        store.write(f"review/{image_id}.json", page.model_dump(mode="json"))
        print(
            f"{image_id}: {page.status}, {len(page.fragments)} regions, {len(page.errors)} issues"
        )
        complete &= page.status != "failed"
    return complete


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    return 0 if run(args.dataset, args.weights, args.output) else 1


if __name__ == "__main__":
    raise SystemExit(main())
