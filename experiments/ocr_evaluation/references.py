"""Read reference metadata without allowing one broken transcript to stop a corpus."""

import hashlib
import json
from pathlib import PurePosixPath

from devbridge.config import Identifier, Model
from tests.ocr_benchmark.benchmark import Sample, digest_file


class ImageId(Model):
    value: Identifier


def read_reference(path, relative):
    parts = PurePosixPath(relative).parts
    if (
        len(parts) != 3
        or parts[0] != "samples"
        or parts[1] not in {"newspaper", "metric_book", "revision_list"}
        or not parts[2].endswith(".json")
    ):
        raise ValueError("Expected canonical samples/CATEGORY/IMAGE_ID.json")
    image_id = ImageId(value=parts[2][:-5]).value
    issue = {"image_id": image_id, "document_type": parts[1], "path": relative}
    data, checksum = None, None
    try:
        raw = path.read_bytes()
        checksum = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw.decode("utf-8-sig"))
        sample = Sample.model_validate(data)
    except (ValueError, OSError) as exc:
        issue.update(
            code="REFERENCE_UNREADABLE" if isinstance(exc, OSError) else "REFERENCE_INVALID",
            message=str(exc),
            synthetic=data.get("synthetic")
            if isinstance(data, dict) and type(data.get("synthetic")) is bool
            else None,
            sample_sha256=checksum,
        )
        sample = None
        if isinstance(data, dict):
            # Keep valid image metadata usable for OCR, but never trust any
            # approvals from a Sample that failed validation. Disk stays intact.
            data["transcript"] = {"status": "missing_reference", "original_text": None}
            if isinstance(data.get("regions", []), list):
                for region in data.get("regions", []):
                    if isinstance(region, dict):
                        region["transcript"] = data["transcript"].copy()
            try:
                sample = Sample.model_validate(data)
            except ValueError:
                pass
        issue["excluded"] = sample is None
    else:
        issue = None
    if sample is not None and (sample.image_id, sample.document_type) != (image_id, parts[1]):
        raise ValueError("Sample path/category/image_id mismatch")
    return sample, checksum, issue


def unavailable_row(issue, track):
    return {
        "image_id": issue["image_id"],
        "document_type": issue["document_type"],
        "synthetic": issue.get("synthetic"),
        "track": track,
        "unit_id": "page",
        "reference_status": "unavailable",
        "status": "NOT_EVALUATED",
        "reasons": [issue["code"]],
        "limitations": ["REFERENCE_METADATA_UNAVAILABLE"],
        "metrics": None,
        "error_analysis": None,
        "reference_sha256": None,
        "hypothesis_sha256": None,
        "result_status": "unavailable",
    }


def verify_image(root, sample):
    from devbridge.config import safe_path

    if digest_file(safe_path(root, sample.image.path)) != sample.image.sha256:
        raise ValueError(f"image checksum mismatch: {sample.image_id}")
