"""Offline benchmark metadata and result validation; no OCR engines or scoring."""

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, JsonValue, field_validator, model_validator

from devbridge.config import Identifier, Model, relative_path, safe_path
from devbridge.errors import DevBridgeError

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, Field(min_length=1)]
Category = Literal["newspaper", "metric_book", "revision_list"]
Box = tuple[int, int, int, int]


def digest_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def digest_json(value: dict) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class HumanReview(Model):
    reviewer_id: Identifier
    checked_at: datetime
    decision: Literal["reviewed", "approved"]
    content_sha256: Digest
    notes: str | None = None

    @field_validator("checked_at")
    @classmethod
    def timezone_required(cls, value):
        if value.utcoffset() is None:
            raise ValueError("checked_at requires a timezone")
        return value


class Transcript(Model):
    status: Literal["missing_reference", "draft", "reviewed", "approved"]
    original_text: str | None
    normalized_text: str | None = None
    normalization_policy: str | None = None
    review: HumanReview | None = None

    @model_validator(mode="after")
    def coherent(self):
        if self.status == "missing_reference":
            if any(
                value is not None
                for value in (
                    self.original_text,
                    self.normalized_text,
                    self.normalization_policy,
                    self.review,
                )
            ):
                raise ValueError("missing_reference cannot contain a transcription or review")
        elif self.original_text is None:
            raise ValueError("a reference text is required, including explicit empty text")
        if self.status in {"reviewed", "approved"}:
            if self.review is None or self.review.decision != self.status:
                raise ValueError("review decision must match reference status")
        elif self.review is not None:
            raise ValueError("draft/missing_reference cannot contain a review")
        if (self.normalized_text is None) != (self.normalization_policy is None):
            raise ValueError("normalized text and its explicit policy must appear together")
        return self


class Image(Model):
    path: str
    sha256: Digest
    width: Annotated[int, Field(strict=True, gt=0)]
    height: Annotated[int, Field(strict=True, gt=0)]

    @field_validator("path")
    @classmethod
    def local_path(cls, value):
        return relative_path(value)


class Source(Model):
    description: Text
    uri: str | None = None
    archive: str | None = None
    region: str | None = None
    rights: str | None = None


class Quality(Model):
    assessment: Literal["good", "fair", "poor", "unknown"]
    issues: list[
        Literal[
            "blur",
            "skew",
            "perspective",
            "low_contrast",
            "bleed_through",
            "cropped",
            "damage",
            "compression",
            "other",
        ]
    ] = Field(default_factory=list)
    notes: str | None = None


class Geometry(Model):
    region_id: Identifier
    bbox: Box
    reading_order: Annotated[int, Field(strict=True, ge=0)]

    @field_validator("region_id")
    @classmethod
    def reserved_page_id(cls, value):
        if value == "page":
            raise ValueError("region_id page is reserved for the whole-page evaluation unit")
        return value

    @field_validator("bbox", mode="before")
    @classmethod
    def integer_pixels(cls, value):
        if not isinstance(value, (list, tuple)) or any(type(v) is not int for v in value):
            raise ValueError("bbox requires integer pixels")
        return value

    @model_validator(mode="after")
    def positive_box(self):
        x0, y0, x1, y1 = self.bbox
        if not (0 <= x0 < x1 and 0 <= y0 < y1):
            raise ValueError("bbox must be [left, top, right, bottom], positive area")
        return self


class ReferenceRegion(Geometry):
    transcript: Transcript


def check_regions(regions: list[Geometry], width: int, height: int):
    if len({r.region_id for r in regions}) != len(regions):
        raise ValueError("duplicate region_id")
    if len({r.reading_order for r in regions}) != len(regions):
        raise ValueError("duplicate reading_order")
    if any(r.bbox[2] > width or r.bbox[3] > height for r in regions):
        raise ValueError("region extends beyond original image")


class Sample(Model):
    schema_version: Literal["1.0"]
    image_id: Identifier
    document_id: Identifier | None = None
    document_type: Category
    synthetic: bool
    page_number: Annotated[int, Field(strict=True, ge=1)]
    image: Image
    source: Source
    language: Text
    script: Literal["printed", "handwritten", "mixed", "unknown"]
    orthography: Literal["prereform", "modern", "mixed", "unknown"]
    quality: Quality
    transcript: Transcript
    regions: list[ReferenceRegion] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistency(self):
        check_regions(self.regions, self.image.width, self.image.height)
        for region in [None, *self.regions]:
            transcript = self.transcript if region is None else region.transcript
            if transcript.review and transcript.review.content_sha256 != reference_digest(
                self, region
            ):
                raise ValueError("review checksum is stale for image, metadata, geometry or text")
        return self


def reference_digest(sample: Sample, region: ReferenceRegion | None = None) -> str:
    """Bind a human assertion to exact image, context, geometry and unchanged text."""
    transcript = sample.transcript if region is None else region.transcript
    context = sample.model_dump(mode="json", exclude={"transcript", "regions"})
    return digest_json(
        {
            "sample": context,
            "geometry": None
            if region is None
            else region.model_dump(mode="json", exclude={"transcript"}),
            "original_text": transcript.original_text,
            "normalized_text": transcript.normalized_text,
            "normalization_policy": transcript.normalization_policy,
        }
    )


def approved_units(sample: Sample) -> list[str]:
    """Eligibility only: never infer a reference from model output or page status."""
    sample = Sample.model_validate_json(sample.model_dump_json())
    units = ["page"] if sample.transcript.status == "approved" else []
    return units + [r.region_id for r in sample.regions if r.transcript.status == "approved"]


class ResultRegion(Geometry):
    recognized_text: str


class Runtime(Model):
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    includes_model_loading: bool


class Device(Model):
    kind: Literal["cpu", "cuda", "mps", "other"]
    name: Text


class RunError(Model):
    code: Text
    message: Text
    region_id: Identifier | None = None


class Result(Model):
    schema_version: Literal["1.0"]
    engine: Text
    model_id: Text
    model_version: Text
    image_id: Identifier
    image_sha256: Digest
    synthetic: bool
    recognized_text: str | None
    regions: list[ResultRegion]
    runtime: Runtime
    device: Device
    configuration: dict[str, JsonValue]
    status: Literal["success", "partial", "failed"]
    errors: list[RunError]

    @model_validator(mode="after")
    def coherent(self):
        if self.status == "success" and (self.recognized_text is None or self.errors):
            raise ValueError("success requires text and no errors")
        if self.status == "partial" and (self.recognized_text is None or not self.errors):
            raise ValueError("partial requires text and error details")
        if self.status == "failed" and (
            self.recognized_text is not None or self.regions or not self.errors
        ):
            raise ValueError("failed requires null text, no regions, and error details")
        return self


def validate_result(result: Result, sample: Sample):
    if (result.image_id, result.image_sha256, result.synthetic) != (
        sample.image_id,
        sample.image.sha256,
        sample.synthetic,
    ):
        raise ValueError("result does not match registered image identity/hash/synthetic flag")
    check_regions(result.regions, sample.image.width, sample.image.height)


def load_sample(path: Path, root: Path) -> Sample:
    sample = Sample.model_validate_json(path.read_text(encoding="utf-8"))
    image_path = safe_path(root, sample.image.path)
    if digest_file(image_path) != sample.image.sha256:
        raise ValueError(f"image checksum mismatch: {sample.image_id}")
    return sample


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
