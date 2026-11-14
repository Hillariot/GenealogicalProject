"""Run a multi-page revision-list pilot against locally staged raster scans."""

import argparse
import json
from pathlib import Path

from genealogy_ocr.api import DocumentRequest, OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Sample, digest_file
from genealogy_ocr.local import LocalStorage, safe_path
from PIL import Image

HERE = Path(__file__).resolve().parent
PROFILE = "revision-list-cpu"


def run(dataset: Path, weights: Path, output: Path) -> bool:
    dataset = dataset.resolve()
    manifest = json.loads((HERE / "ocr-06-sources.json").read_text(encoding="utf-8"))
    catalog = json.loads(
        (HERE.parent / "profiles/ocr-06-revision.json").read_text(encoding="utf-8")
    )
    service = OCRService(dataset, weights, {PROFILE: Profile.model_validate(catalog[PROFILE])})
    document_id = manifest["document_id"]
    pages, refs = [], {}
    for entry in manifest["pages"]:
        number = entry["page_number"]
        page_id = f"{document_id}-p{number:02d}"
        path = safe_path(dataset, entry["path"])
        if digest_file(path) != entry["sha256"]:
            raise ValueError(f"Scan checksum differs for {page_id}")
        with Image.open(path) as raster:
            width, height = raster.size
        refs[page_id] = f"{manifest['source_uri']}#page={number}"
        pages.append(
            PageRequest.model_validate(
                {
                    "processing_id": f"run-{page_id}",
                    "source_ids": {
                        "source_id": manifest["source_id"],
                        "document_id": document_id,
                        "page_id": page_id,
                    },
                    "image_id": page_id,
                    "image": {
                        "path": entry["path"],
                        "sha256": entry["sha256"],
                        "width": width,
                        "height": height,
                    },
                    "document_type": "revision_list",
                    "page_number": number,
                    "source": {
                        "description": entry["description"],
                        "uri": refs[page_id],
                        "archive": manifest["archive"],
                        "rights": manifest["rights"],
                    },
                    "script": "mixed",
                    "orthography": "prereform",
                    "model": PROFILE,
                }
            )
        )
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    request = DocumentRequest(document_id=document_id, pages=pages)
    outcome = service.recognize_document(request)
    view = outcome.to_ocr_result(image_refs=refs)
    store.write("review.json", view.model_dump(mode="json"))
    for page in outcome.pages:
        request_page = page.request
        image_id = request_page.image_id
        sample = Sample.model_validate(
            {
                **request_page.model_dump(
                    exclude={
                        "processing_id",
                        "source_ids",
                        "model",
                        "fallback_model",
                        "allow_fallback",
                    }
                ),
                "document_id": document_id,
                "quality": {"assessment": "unknown"},
                "transcript": {"status": "missing_reference", "original_text": None},
            }
        )
        result = page.attempts[-1].result
        raw = result.model_dump(mode="json")
        if result.status != "failed":
            raw["configuration"].pop("diagnostics", None)
        store.write(f"samples/revision_list/{image_id}.json", sample.model_dump(mode="json"))
        store.write(f"results/{image_id}.json", raw)
        print(
            f"{image_id}: {page.status}, {len(result.regions)} regions, {len(result.errors)} issues"
        )
    return all(page.status != "failed" for page in outcome.pages)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    return 0 if run(args.dataset, args.weights, args.output) else 1


if __name__ == "__main__":
    raise SystemExit(main())
