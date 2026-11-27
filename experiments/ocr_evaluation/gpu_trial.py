"""Inspect the approved corpus or explicitly collect trials through the existing GPU Gateway."""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path

from genealogy_ocr.data import (
    Category,
    Sample,
    digest_file,
    digest_json,
    reference_digest,
    validate_result,
)
from pydantic import ValidationError

from devbridge.errors import DevBridgeError
from devbridge.storage import LocalStorage
from experiments.ocr_evaluation.evaluate import (
    EvaluationConfig,
    evaluate_dataset,
    export_report,
    load_corpus,
)

DOCUMENT_TYPES = ("newspaper", "metric_book", "revision_list")
ENGINES = ("manuscript", "crnn", "kansallis")


def approved_inventory(samples: dict[str, Sample], document_type: Category | None) -> dict:
    categories = (document_type,) if document_type else DOCUMENT_TYPES
    real = Counter(
        (sample.document_type, sample.transcript.status)
        for sample in samples.values()
        if not sample.synthetic
    )
    return {
        "approved_real_pages": {category: real[category, "approved"] for category in categories},
        "real_pages_by_reference_status": {
            category: {
                status: count for (kind, status), count in sorted(real.items()) if kind == category
            }
            for category in categories
        },
        "synthetic_pages_excluded": sum(sample.synthetic for sample in samples.values()),
        "categories_without_approved_pages": [
            category for category in categories if not real[category, "approved"]
        ],
    }


def execution_summary(report, selected: dict[str, Sample], engines: tuple[str, ...]) -> dict:
    """Summarize all versions together for operations only; leave quality split by model version."""
    executions = [
        (model["engine"], execution)
        for model in report["models"]
        for execution in model["executions"]
    ]
    operations = {}
    for engine in engines:
        groups = {}
        for category in ("all", *DOCUMENT_TYPES):
            page_ids = {
                key
                for key, page in selected.items()
                if category == "all" or page.document_type == category
            }
            records = [
                record
                for provider, record in executions
                if provider == f"gpu-node-{engine}" and record["image_id"] in page_ids
            ]
            states = Counter(record["status"] for record in records)
            groups[category] = {
                "expected_pages": len(page_ids),
                "missing_pages": len(page_ids - {record["image_id"] for record in records}),
                "success": states["success"],
                "partial": states["partial"],
                "failed": states["failed"],
                "wall_seconds": sum(record["runtime"]["seconds"] for record in records),
                "errors_by_code": dict(
                    Counter(error["code"] for record in records for error in record["errors"])
                ),
            }
        operations[engine] = groups
    return operations


async def collect_results(root, selected, engines, settings, store):
    # Keep Backend imports on this explicit execution path; inventory/reporting stay offline.
    from genealogy_api.remote_ocr import recognize_remote_page, remote_profile
    from genealogy_ocr.api import PageRequest

    for engine in engines:
        for sample in selected.values():
            request = PageRequest(
                processing_id="trial-"
                + digest_json({"engine": engine, "image": sample.image_id})[:32],
                source_ids={
                    "source_id": sample.image_id,
                    "document_id": sample.document_id or sample.image_id,
                    "page_id": sample.image_id,
                },
                image_id=sample.image_id,
                image=sample.image,
                document_type=sample.document_type,
                page_number=sample.page_number,
                source=sample.source,
                language=sample.language,
                script=sample.script,
                orthography=sample.orthography,
                synthetic=sample.synthetic,
                model=remote_profile(engine),
            )
            page = await recognize_remote_page(settings, request, root, engine=engine)
            result = page.attempts[-1].result
            validate_result(result, sample)
            store.write(f"runs/{engine}/{sample.image_id}.json", result.model_dump(mode="json"))


def run_trial(root, output, samples, sample_hashes, inventory, config, engines, timeout):
    from genealogy_api import remote_ocr
    from genealogy_api.config import Settings
    from genealogy_ocr import layout

    try:
        settings = Settings(
            _env_file=None,
            postgres_password="evaluation-unused",
            processing_enabled=False,
            ocr_node_compare_engines=[],
            ocr_node_compare_document_id=None,
            ocr_page_timeout_seconds=timeout,
        )
    except ValidationError:
        raise ValueError("Invalid GPU Gateway settings in the environment") from None
    if not settings.ocr_node_url:
        raise ValueError("Set OCR_NODE_URL to the authorized GPU Gateway origin")
    remote_ocr.node_token(settings)

    selected = {
        key: sample
        for key, sample in samples.items()
        if not sample.synthetic and sample.transcript.status == "approved"
    }
    output = output.resolve()
    if output.is_relative_to(root):
        raise ValueError("Use a new output directory outside the benchmark corpus")
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    manifest = {
        **inventory,
        "engines": list(engines),
        "timeout_seconds_per_model_and_page": timeout,
        "implementation_sha256": {
            "collector": digest_file(Path(__file__)),
            "remote_adapter": digest_file(Path(remote_ocr.__file__)),
            "layout": digest_file(Path(layout.__file__)),
        },
        "approved_pages": {
            key: {
                "image_sha256": sample.image.sha256,
                "sample_sha256": sample_hashes[key],
                "reference_sha256": reference_digest(sample),
            }
            for key, sample in selected.items()
        },
    }
    store.write("trial.json", manifest)
    asyncio.run(collect_results(root, selected, engines, settings, store))
    run_dirs = [output / "runs" / engine for engine in engines]
    report = evaluate_dataset(root, run_dirs, config)
    if report["samples_sha256"] != sample_hashes:
        raise ValueError("Benchmark metadata changed during collection; raw results were retained")
    report["gpu_trial_operations"] = execution_summary(report, selected, engines)
    export_report(report, output / "evaluation")
    return {
        **inventory,
        "status": report["status"],
        "input_errors": len(report["input_errors"]),
        "report": str(output / "evaluation" / "report.json"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark-root", type=Path, required=True)
    parser.add_argument("--document-type", choices=DOCUMENT_TYPES)
    parser.add_argument(
        "--run-gpu", action="store_true", help="Explicitly send approved scans to the Gateway"
    )
    parser.add_argument(
        "--output", type=Path, help="New output directory outside the benchmark root"
    )
    parser.add_argument(
        "--engine", choices=ENGINES, action="append", help="Repeat to select multiple models"
    )
    parser.add_argument("--timeout", type=int, default=180, help="Seconds per model and page")
    args = parser.parse_args(argv)
    engines = tuple(args.engine or ENGINES)
    if len(set(engines)) != len(engines):
        parser.error("Select each engine at most once")
    if not 1 <= args.timeout <= 3600:
        parser.error("--timeout must be between 1 and 3600 seconds")
    if args.run_gpu and args.output is None:
        parser.error("--run-gpu requires --output")

    try:
        root = args.benchmark_root.resolve()
        config = EvaluationConfig(
            document_type=args.document_type, soft_enabled=False, approved_pages_only=True
        )
        samples, hashes, _ = load_corpus(root, config.document_type)
        inventory = approved_inventory(samples, config.document_type)
        ready = any(inventory["approved_real_pages"].values())
        summary = {**inventory, "status": "READY" if ready else "NO_APPROVED_REAL_PAGES"}
        if not args.run_gpu or not ready:
            print(json.dumps(summary))
            return 2 if args.run_gpu else 0
        summary = run_trial(
            root, args.output, samples, hashes, inventory, config, engines, args.timeout
        )
        print(json.dumps(summary))
        return int(summary["status"] != "EVALUATED" or bool(summary["input_errors"]))
    except (ValueError, OSError, DevBridgeError, ImportError) as exc:
        parser.exit(2, f"GPU OCR trial: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
