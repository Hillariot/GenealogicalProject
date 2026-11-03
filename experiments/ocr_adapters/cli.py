"""Run selected OCR adapters against registered benchmark samples."""

import argparse
import json
import logging
from pathlib import Path

from pydantic import Field, model_validator

from devbridge.config import Model
from devbridge.errors import DevBridgeError
from devbridge.storage import LocalStorage
from experiments.ocr_adapters.adapters import EngineConfig, run_ocr
from tests.ocr_benchmark.benchmark import load_sample


class RunConfig(Model):
    schema_version: str = "1.0"
    engines: list[EngineConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def unique(self):
        if self.schema_version != "1.0":
            raise ValueError("Unsupported config schema_version")
        if len({c.engine for c in self.engines}) != len(self.engines):
            raise ValueError(
                "Use separate run directories for multiple configurations of one engine"
            )
        return self


def run_dataset(
    benchmark_root: Path,
    weights_root: Path,
    output: Path,
    config: RunConfig,
    selected_ids: list[str] | None = None,
) -> list:
    benchmark_root = benchmark_root.resolve()
    samples = []
    for path in sorted((benchmark_root / "samples").glob("*/*.json")):
        if not path.resolve().is_relative_to(benchmark_root):
            raise ValueError("Sample path escapes benchmark root")
        if selected_ids and path.stem not in selected_ids:
            continue
        sample = load_sample(path, benchmark_root)
        if path.parent.name != sample.document_type or path.stem != sample.image_id:
            raise ValueError("Sample path/category/id mismatch")
        if not selected_ids or sample.image_id in selected_ids:
            samples.append(sample)
    ids = [s.image_id for s in samples]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("No registered samples selected, or duplicate image IDs")
    if selected_ids and set(selected_ids) - set(ids):
        raise ValueError("Unknown --image-id (register sample JSON first)")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    results = []
    for sample in samples:
        for engine in config.engines:
            result = run_ocr(sample, benchmark_root, engine, weights_root)
            # Same Result v1.0; direct JSON files in benchmark/runs/RUN_ID are discovered by its validator.
            store.write(f"{engine.engine}-{sample.image_id}.json", result.model_dump(mode="json"))
            results.append(result)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark-root", type=Path, required=True)
    parser.add_argument("--weights-root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--output", type=Path, required=True, help="New run directory, never overwritten"
    )
    parser.add_argument("--engine", action="append", choices=["tesseract", "paddleocr", "easyocr"])
    parser.add_argument("--image-id", action="append")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        config = RunConfig.model_validate_json(args.config.read_text(encoding="utf-8-sig"))
        if args.engine:
            requested = set(args.engine)
            available = {c.engine for c in config.engines}
            if requested - available:
                parser.error("Selected engine is absent from --config")
            config = RunConfig(engines=[c for c in config.engines if c.engine in requested])
        results = run_dataset(
            args.benchmark_root, args.weights_root, args.output, config, args.image_id
        )
        counts = {
            status: sum(r.status == status for r in results)
            for status in ["success", "partial", "failed"]
        }
        print(json.dumps(counts))
        return 0 if not counts["partial"] and not counts["failed"] else 1
    except (ValueError, OSError, DevBridgeError) as exc:
        parser.exit(2, f"OCR adapters: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
