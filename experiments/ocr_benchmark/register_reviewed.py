"""Register an existing manually reviewed real reference without changing the source dataset."""

import argparse
from pathlib import Path

from genealogy_ocr.data import HumanReview, Sample, digest_file, reference_digest
from genealogy_ocr.local import LocalStorage, safe_path


def register(root: Path, sample_path: str, review_path: Path, output: Path):
    sample = Sample.model_validate_json(
        safe_path(root.resolve(), sample_path).read_text(encoding="utf-8")
    )
    if sample.synthetic or sample.transcript.status != "draft" or sample.transcript.review:
        raise ValueError("Only a real draft without an existing review may be registered")
    if any(r.transcript.status != "missing_reference" for r in sample.regions):
        raise ValueError(
            "Register page review separately; region references need their own reviewed workflow"
        )
    review = HumanReview.model_validate_json(review_path.read_text(encoding="utf-8"))
    if review.decision != "approved" or review.content_sha256 != reference_digest(sample):
        raise ValueError("Exact manually approved reference checksum is required")
    image = safe_path(root.resolve(), sample.image.path)
    if digest_file(image) != sample.image.sha256:
        raise ValueError("Image checksum differs")
    # No generated reviewer, timestamp or approval. Caller supplies exact manual evidence.
    data = sample.model_dump(mode="json")
    data["transcript"].update(status="approved", review=review.model_dump(mode="json"))
    validated = Sample.model_validate(data)
    output = output.absolute()
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    store.write_bytes(sample.image.path, image.read_bytes())
    store.write(
        f"samples/{sample.document_type}/{sample.image_id}.json", validated.model_dump(mode="json")
    )
    store.write("manual-review.json", review.model_dump(mode="json"))
    return output


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--sample", required=True)
    p.add_argument("--manual-review", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    try:
        print(register(args.root, args.sample, args.manual_review, args.output))
    except (OSError, ValueError) as exc:
        p.exit(1, f"Reference registration refused: {exc}\n")


if __name__ == "__main__":
    main()
