"""Stage the OCR-08 control set from local originals and existing pilot results."""

import argparse
import json
from pathlib import Path

from genealogy_ocr.adapters import run_ocr
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Sample, digest_file, load_sample
from genealogy_ocr.local import LocalStorage, safe_path
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
LEGACY = ROOT / "tests/ocr_benchmark"
RECOGNITION = ROOT / "examples/genealogy-service/services/recognition"


def stage(output, metric_scans, revision_scans, executable, weights):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    for pilot, scans in (("ocr-05", metric_scans), ("ocr-06", revision_scans)):
        evidence = RECOGNITION / "pilots" / pilot
        for path in sorted((evidence / "samples").glob("*/*.json")):
            sample = load_sample(path, scans.resolve())
            store.write_bytes(
                sample.image.path, safe_path(scans.resolve(), sample.image.path).read_bytes()
            )
            sample_path = f"samples/{sample.document_type}/{path.name}"
            # The empty draft is a transcription template. Human entry and approval are separate.
            if sample.transcript.status == "missing_reference":
                sample.transcript.status = "draft"
                sample.transcript.original_text = ""
            store.write(sample_path, sample.model_dump(mode="json"))
            store.write_bytes(
                f"runs/{pilot}/{path.name}", (evidence / "results" / path.name).read_bytes()
            )

    profiles = {
        name: Profile.model_validate(profile)
        for name, profile in json.loads(
            (RECOGNITION / "profiles/ocr-04-newspaper.json").read_text(encoding="utf-8")
        ).items()
    }
    legacy = json.loads((LEGACY / "manifest.json").read_text(encoding="utf-8"))
    for entry in legacy:
        source = LEGACY / "images" / entry["image"]
        with Image.open(source) as raster:
            width, height = raster.size
        path = f"images/{source.name}"
        store.write_bytes(path, source.read_bytes())
        sample = Sample.model_validate(
            {
                "schema_version": "1.0",
                "image_id": entry["id"],
                "document_type": "newspaper",
                "synthetic": False,
                "page_number": 1,
                "source": {"description": "Legacy newspaper control set"},
                "image": {
                    "path": path,
                    "sha256": digest_file(source),
                    "width": width,
                    "height": height,
                },
                "language": "ru",
                "script": "printed",
                "orthography": "unknown",
                "quality": {"assessment": "unknown"},
                "transcript": {
                    "status": "draft",
                    "original_text": (LEGACY / "references" / entry["transcription"])
                    .read_bytes()
                    .decode("utf-8-sig"),
                },
            }
        )
        store.write(f"samples/newspaper/{sample.image_id}.json", sample.model_dump(mode="json"))
        if executable is None:
            continue
        for name, profile in profiles.items():
            profile.adapter.executable = str(executable.resolve())
            result = run_ocr(sample, output, profile.adapter, weights.resolve())
            if profile.expected_model_version and result.status != "failed":
                if result.model_version != profile.expected_model_version:
                    raise ValueError(f"Weight inventory does not match profile {name}")
            raw = result.model_dump(mode="json")
            raw["configuration"].get("adapter", {}).pop("executable", None)
            raw["configuration"].pop("diagnostics", None)
            store.write(f"runs/{name}/{sample.image_id}.json", raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--metric-scans", type=Path, required=True)
    parser.add_argument("--revision-scans", type=Path, required=True)
    parser.add_argument("--tesseract", type=Path)
    parser.add_argument("--weights", type=Path, help="Root with tesseract/ and iskra/ directories")
    args = parser.parse_args()
    if (args.tesseract is None) != (args.weights is None):
        parser.error("--tesseract and --weights must be provided together")
    stage(args.output, args.metric_scans, args.revision_scans, args.tesseract, args.weights)


if __name__ == "__main__":
    main()
