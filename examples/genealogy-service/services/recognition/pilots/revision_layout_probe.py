"""Compare raw SLANet-plus cell geometry and logical indices with archival scans."""

import argparse
import json
from pathlib import Path

from genealogy_ocr.data import digest_file
from genealogy_ocr.local import LocalStorage, safe_path
from PIL import Image
from rapid_table import RapidTable, RapidTableInput

HERE = Path(__file__).resolve().parent
MODEL_SHA256 = "d57a942af6a2f57d6a4a0372573c696a2379bf5857c45e2ac69993f3b334514b"
CROP = (200, 665, 1230, 1870)


def geometry(output):
    return {
        "polygons_xy": [
            box.tolist() if box is not None and box.size == 8 else None
            for box in output.cell_bboxes
        ],
        "logical_spans": output.logic_points,
    }


def run(dataset: Path, weights: Path, output: Path):
    dataset, output = dataset.resolve(), output.resolve()
    if digest_file(weights) != MODEL_SHA256:
        raise ValueError("Unexpected SLANet-plus model")
    manifest = json.loads((HERE / "ocr-06-sources.json").read_text(encoding="utf-8"))
    engine = RapidTable(RapidTableInput(model_dir_or_path=weights.resolve(), use_ocr=False))
    sheets = {}
    for page in manifest["pages"]:
        path = safe_path(dataset, page["path"])
        if digest_file(path) != page["sha256"]:
            raise ValueError(f"Scan checksum differs: {page['path']}")
        sheets[page["path"]] = geometry(engine(str(path)))
    with Image.open(safe_path(dataset, manifest["pages"][0]["path"])) as image:
        # The probe is only for comparison. Crop coordinates are local to this patch.
        cropped = image.crop(CROP)
        crop_output = geometry(engine(cropped))
    LocalStorage(output.parent).write(
        output.name,
        {
            "model": "SLANet-plus",
            "model_sha256": MODEL_SHA256,
            "full_page_predictions": sheets,
            "crop": {"page_number": 1, "bbox": CROP, **crop_output},
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.dataset, args.model, args.output)


if __name__ == "__main__":
    main()
