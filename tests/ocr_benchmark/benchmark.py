"""Benchmark-only dataset validation and CLI; shared types live in genealogy-ocr."""

import argparse
import json
from pathlib import Path

from genealogy_ocr.data import (
    Box as Box,
)
from genealogy_ocr.data import (
    Category as Category,
)
from genealogy_ocr.data import (
    Device as Device,
)
from genealogy_ocr.data import (
    Digest as Digest,
)
from genealogy_ocr.data import (
    Geometry as Geometry,
)
from genealogy_ocr.data import (
    HumanReview as HumanReview,
)
from genealogy_ocr.data import (
    Image as Image,
)
from genealogy_ocr.data import (
    Quality as Quality,
)
from genealogy_ocr.data import (
    ReferenceRegion as ReferenceRegion,
)
from genealogy_ocr.data import (
    Result as Result,
)
from genealogy_ocr.data import (
    ResultRegion as ResultRegion,
)
from genealogy_ocr.data import (
    RunError as RunError,
)
from genealogy_ocr.data import (
    Runtime as Runtime,
)
from genealogy_ocr.data import (
    Sample as Sample,
)
from genealogy_ocr.data import (
    Source as Source,
)
from genealogy_ocr.data import (
    Text as Text,
)
from genealogy_ocr.data import (
    Transcript as Transcript,
)
from genealogy_ocr.data import (
    approved_units as approved_units,
)
from genealogy_ocr.data import (
    check_regions as check_regions,
)
from genealogy_ocr.data import (
    digest_file as digest_file,
)
from genealogy_ocr.data import (
    digest_json as digest_json,
)
from genealogy_ocr.data import (
    load_sample as load_sample,
)
from genealogy_ocr.data import (
    reference_digest as reference_digest,
)
from genealogy_ocr.data import (
    validate_result as validate_result,
)

from devbridge.config import safe_path
from devbridge.errors import DevBridgeError


def validate_dataset(root: Path) -> dict:
    """Read-only, local validation; references may be incomplete, never fabricated."""
    root = root.resolve()
    if not (root / "samples").is_dir():
        raise ValueError("benchmark samples directory does not exist")
    samples = {}
    for path in sorted((root / "samples").glob("*/*.json")):
        if not path.resolve().is_relative_to(root):
            raise ValueError("sample file escapes benchmark root")
        sample = load_sample(path, root)
        if path.parent.name != sample.document_type or path.stem != sample.image_id:
            raise ValueError(f"sample path/category/id mismatch: {path}")
        if sample.image_id in samples:
            raise ValueError(f"duplicate image_id: {sample.image_id}")
        samples[sample.image_id] = sample
    results = 0
    for path in sorted((root / "runs").glob("*/*.json")):
        if not path.resolve().is_relative_to(root):
            raise ValueError("result file escapes benchmark root")
        result = Result.model_validate_json(path.read_text(encoding="utf-8"))
        if result.image_id not in samples:
            raise ValueError(f"unknown result image_id: {result.image_id}")
        validate_result(result, samples[result.image_id])
        results += 1
    return {
        "samples": len(samples),
        "results": results,
        "eligible_real": {
            s.image_id: approved_units(s)
            for s in samples.values()
            if not s.synthetic and approved_units(s)
        },
        "eligible_synthetic": {
            s.image_id: approved_units(s)
            for s in samples.values()
            if s.synthetic and approved_units(s)
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["validate", "schema", "hash", "review-hash"])
    parser.add_argument("--root", type=Path, default=Path(__file__).parent)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--region", help="region_id; omit for whole page")
    parser.add_argument("--kind", choices=["sample", "result"], default="sample")
    args = parser.parse_args()
    try:
        if args.command == "validate":
            value = validate_dataset(args.root)
        elif args.command == "schema":
            value = (Sample if args.kind == "sample" else Result).model_json_schema()
        else:
            if args.file is None:
                parser.error("--file is required")
            path = safe_path(args.root.resolve(), args.file.as_posix())
            if args.command == "hash":
                value = digest_file(path)
            else:
                # Remove human assertions only in memory to compute the next exact digest.
                data = json.loads(path.read_text(encoding="utf-8"))
                for transcript in [
                    data["transcript"],
                    *[r["transcript"] for r in data.get("regions", [])],
                ]:
                    if transcript["status"] in {"reviewed", "approved"}:
                        transcript.update(status="draft", review=None)
                sample = Sample.model_validate(data)
                if digest_file(safe_path(args.root, sample.image.path)) != sample.image.sha256:
                    raise ValueError("image checksum mismatch")
                region = None
                if args.region:
                    region = next((r for r in sample.regions if r.region_id == args.region), None)
                    if region is None:
                        raise ValueError("unknown region_id")
                value = reference_digest(sample, region)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, DevBridgeError, KeyError, TypeError) as exc:
        parser.exit(1, f"Invalid benchmark: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
