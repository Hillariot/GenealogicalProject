"""One command for local smoke, inference and approved-reference evaluation."""

import argparse
import json
import logging
from pathlib import Path

from devbridge.errors import DevBridgeError
from experiments.ocr_benchmark.config import Plan
from experiments.ocr_benchmark.runner import run


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["smoke", "inference", "evaluate"], default="smoke")
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="Root for validated relative plan paths"
    )
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--run-id")
    parser.add_argument(
        "--results",
        action="append",
        help="Canonical Result JSON or flat model directory relative to --root; repeat for multiple models (evaluate only)",
    )
    parser.add_argument(
        "--input-run", help="Relative path to completed smoke/inference run (evaluate only)"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        plan = Plan.model_validate_json(args.config.read_text(encoding="utf-8-sig"))
        if args.input_run:
            if args.mode != "evaluate":
                parser.error("--input-run is only valid for evaluate")
            plan = Plan.model_validate(
                {**plan.model_dump(mode="json"), "input_run": args.input_run}
            )
        if args.results:
            if args.mode != "evaluate":
                parser.error("--results is only valid for evaluate")
            plan = Plan.model_validate(
                {**plan.model_dump(mode="json"), "saved_results": args.results}
            )
        output = run(args.root, plan, args.mode, args.run_id)
        state = json.loads((output / "run.json").read_text(encoding="utf-8"))
        print(
            json.dumps(
                {"run_id": state["run_id"], "status": state["status"], "output": str(output)}
            )
        )
        return 0 if state["status"] == "success" else 1
    except (ValueError, OSError, DevBridgeError) as exc:
        parser.exit(2, f"OCR benchmark: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
