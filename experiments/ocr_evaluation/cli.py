"""Export approved-reference OCR/HTR quality reports without running OCR models."""

import argparse
import json
from pathlib import Path

from devbridge.errors import DevBridgeError
from experiments.ocr_evaluation.evaluate import EvaluationConfig, evaluate_dataset, export_report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark-root", type=Path, required=True)
    parser.add_argument(
        "--results",
        type=Path,
        action="append",
        required=True,
        help="Canonical Result JSON file or flat run directory; repeat for multiple runs",
    )
    parser.add_argument("--output", type=Path, required=True, help="New report directory")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--track", choices=["page", "regions"])
    parser.add_argument("--document-type", choices=["newspaper", "metric_book", "revision_list"])
    parser.add_argument("--include-synthetic", action="store_true")
    parser.add_argument("--no-soft", action="store_true")
    parser.add_argument(
        "--approved-pages-only",
        action="store_true",
        help="Restrict the page cohort to approved references",
    )
    args = parser.parse_args()
    try:
        config = (
            EvaluationConfig.model_validate_json(args.config.read_text(encoding="utf-8-sig"))
            if args.config
            else EvaluationConfig()
        )
        if args.track:
            config.track = args.track
        if args.document_type:
            config.document_type = args.document_type
        if args.include_synthetic:
            config.include_synthetic = True
        if args.no_soft:
            config.soft_enabled = False
        if args.approved_pages_only:
            config.approved_pages_only = True
        report = evaluate_dataset(args.benchmark_root, args.results, config)
        export_report(report, args.output)
        print(
            json.dumps(
                {
                    "status": report["status"],
                    "models": len(report["models"]),
                    "input_errors": len(report["input_errors"]),
                    "report": str(args.output / "report.json"),
                }
            )
        )
        return 1 if report["input_errors"] else 0
    except (ValueError, OSError, DevBridgeError) as exc:
        parser.exit(2, f"OCR evaluation: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
