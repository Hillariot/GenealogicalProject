"""Report composition; all quality calculations use the existing JiWER evaluator."""

from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from devbridge.config import safe_path
from devbridge.errors import DevBridgeError
from devbridge.storage import LocalStorage
from experiments.ocr_evaluation.evaluate import (
    aggregate,
    compare,
    csv_text,
    export_report,
    metric_columns,
    paired_comparisons,
    resource_summary,
)
from experiments.ocr_evaluation.markdown import quality_markdown
from experiments.ocr_evaluation.references import unavailable_row
from tests.ocr_benchmark.benchmark import (
    Result,
    digest_file,
    digest_json,
    load_sample,
    validate_result,
)

SCRIPTS = ["printed", "handwritten", "mixed", "unknown"]
CATEGORIES = ["newspaper", "metric_book", "revision_list"]


def load_records(source: Path, records: list, samples: list) -> tuple[dict, list]:
    grouped, errors = defaultdict(list), []
    originals = {s.image_id: s for s in samples}
    for record in records:
        key = (record["model"], record["variant"], record["image_id"], record["unit"])
        try:
            result_path = safe_path(source, record["result_path"])
            metadata_path = safe_path(source, record["metadata_path"])
            if (
                digest_file(result_path) != record["result_sha256"]
                or digest_file(metadata_path) != record["metadata_sha256"]
            ):
                raise ValueError("Saved result or preparation metadata checksum mismatch")
            raw = Result.model_validate_json(result_path.read_text(encoding="utf-8"))
            derived = load_sample(safe_path(source, record["derived_sample"]), source)
            validate_result(raw, derived)
            metadata = LocalStorage(source).read(record["metadata_path"])
            original = originals[record["image_id"]]
            unit = "page" if metadata["region"] is None else metadata["region"]["region_id"]
            if unit != "page":
                reference = next((r for r in original.regions if r.region_id == unit), None)
                if (
                    reference is None
                    or list(reference.bbox) != metadata["region"]["bbox"]
                    or reference.reading_order != metadata["region"]["reading_order"]
                ):
                    raise ValueError(
                        "Manual region boundaries or reading order changed since inference"
                    )
            if (
                original.image.sha256 != record["source_image_sha256"]
                or metadata["source"]["sha256"] != original.image.sha256
                or metadata["variant"]["name"] != record["variant"]
                or unit != record["unit"]
                or derived.image.sha256 != metadata["output"]["sha256"]
                or derived.image.path != "prepared/" + metadata["output"]["path"]
            ):
                raise ValueError("Input lineage does not match original, variant or crop")
            # Scope geometry comes from preparation, never trust a hand-edited index flag.
            record = {
                **record,
                "geometry_unchanged": metadata["region"] is None
                and not metadata["variant"]["rotation_deg"]
                and metadata["variant"]["scale"] in {None, 1},
                "content_may_be_clipped": bool(metadata["variant"]["rotation_deg"]),
            }
            grouped[key].append((raw, record))
        except (ValueError, OSError, KeyError, DevBridgeError) as exc:
            grouped[key].append((None, record))
            errors.append(
                {
                    "stage": "evaluate",
                    "result_path": record["result_path"],
                    "code": type(exc).__name__,
                    "message": str(exc),
                }
            )
    return grouped, errors


def identity(raw: Result) -> dict:
    return {
        "engine": raw.engine,
        "model_id": raw.model_id,
        "model_version": raw.model_version,
        "device": raw.device.model_dump(mode="json"),
        "engine_version": raw.configuration.get("engine_version", "unavailable"),
    }


def report_and_export(store, source, samples, records, models, plan, state, project):
    grouped, input_errors = load_records(source, records, samples)
    reference_errors = state["inputs"].get("reference_errors", [])
    input_errors.extend(reference_errors)
    state["errors"].extend(input_errors)
    all_rows, report_models, summary_rows, execution_rows = [], [], [], []
    cohorts = sorted(
        {s.synthetic for s in samples if not s.synthetic or plan.evaluation.include_synthetic}
    )
    # Keep empty panels even if the selected cohort has no samples.
    cohorts = cohorts or [False]
    for model in models:
        for variant in plan.preparation.variants:
            for synthetic in cohorts:
                selected = [s for s in samples if s.synthetic == synthetic]
                applicable = [
                    raw
                    for key, pairs in grouped.items()
                    if key[0] == model["name"] and key[1] == variant.name
                    for raw, _ in pairs
                    if raw is not None and raw.synthetic == synthetic
                ]
                identities = {digest_json(identity(raw)): identity(raw) for raw in applicable}
                identities = identities or {
                    "unavailable": {
                        "engine": model["name"],
                        "model_id": model["name"],
                        "model_version": "unavailable",
                        "engine_version": "unavailable",
                        "device": {"kind": "cpu", "name": "unavailable"},
                    }
                }
                for actual_id, actual in identities.items():
                    group_id = digest_json(
                        {
                            "alias": model["name"],
                            "variant": variant.name,
                            "synthetic": synthetic,
                            "actual": actual,
                        }
                    )
                    common = {
                        "model_group_id": group_id,
                        "run_id": state["run_id"],
                        **{k: actual[k] for k in ["engine", "model_id", "model_version"]},
                    }
                    rows, pages, executions = [], [], []
                    for sample in selected:
                        issue = next(
                            (e for e in reference_errors if e["image_id"] == sample.image_id), None
                        )
                        targets = (
                            ["page"]
                            if plan.target == "page"
                            else [r.region_id for r in sample.regions]
                        )
                        targets = targets or ["page"]
                        page_rows = []
                        for unit in targets:
                            pairs = grouped.get(
                                (model["name"], variant.name, sample.image_id, unit), []
                            )
                            raw, record = pairs[0] if len(pairs) == 1 else (None, None)
                            reason = "DUPLICATE_RESULT" if len(pairs) > 1 else None
                            if len(pairs) == 1 and raw is None:
                                reason = "INPUT_VALIDATION_FAILED"
                            if raw is not None and digest_json(identity(raw)) != actual_id:
                                raw, reason = None, "OTHER_MODEL_VERSION_OR_DEVICE"
                            view = project(sample, raw, record) if raw is not None else None
                            compared, _ = compare(
                                sample, view, plan.evaluation, issue["code"] if issue else reason
                            )
                            if plan.target == "regions":
                                compared = [r for r in compared if r["unit_id"] == unit]
                            for row in compared:
                                row.update(**common, script=sample.script)
                                if record and record["content_may_be_clipped"]:
                                    row["limitations"].append("ROTATION_MAY_CLIP_CONTENT")
                            page_rows.extend(compared)
                            if raw is not None:
                                view_path = f"comparison/{group_id}/{sample.image_id}/{unit}.json"
                                store.write(view_path, view.model_dump(mode="json"))
                                executions.append(
                                    {
                                        "image_id": sample.image_id,
                                        "unit": unit,
                                        "result_path": str(
                                            safe_path(source, record["result_path"])
                                        ),
                                        "result_sha256": record["result_sha256"],
                                        "status": raw.status,
                                        "runtime": raw.runtime.model_dump(mode="json"),
                                        "resources": raw.configuration.get("resources"),
                                        "errors": [e.model_dump(mode="json") for e in raw.errors],
                                        "engine_version": actual["engine_version"],
                                        "runtime_versions": raw.configuration.get(
                                            "runtime_versions"
                                        ),
                                    }
                                )
                        rows.extend(page_rows)
                        pages.append(
                            {
                                "image_id": sample.image_id,
                                "document_type": sample.document_type,
                                "script": sample.script,
                                "summary": aggregate(page_rows),
                            }
                        )
                    for issue in reference_errors:
                        if issue["excluded"] and issue.get("synthetic") in {None, synthetic}:
                            rows.append(
                                {
                                    **unavailable_row(issue, plan.evaluation.track),
                                    **common,
                                    "script": "unknown",
                                }
                            )
                    summary = aggregate(rows)
                    cohort = "synthetic" if synthetic else "real"
                    entry = {
                        "group_id": group_id,
                        "run_id": state["run_id"],
                        **actual,
                        "alias": model["name"],
                        "variant": variant.name,
                        "cohort": cohort,
                        "configuration": model,
                        "summary": summary,
                        "pages": pages,
                        "executions": executions,
                        "runtime_seconds_total": sum(e["runtime"]["seconds"] for e in executions),
                        "resources": resource_summary(executions),
                        "by_document_type": {
                            c: aggregate([r for r in rows if r["document_type"] == c])
                            for c in CATEGORIES
                        },
                        "by_script": {
                            s: aggregate([r for r in rows if r["script"] == s]) for s in SCRIPTS
                        },
                    }
                    report_models.append(entry)
                    all_rows.extend(rows)
                    for script in SCRIPTS:
                        for category in CATEGORIES:
                            panel = aggregate(
                                [
                                    r
                                    for r in rows
                                    if r["script"] == script and r["document_type"] == category
                                ]
                            )
                            summary_rows.append(
                                {
                                    "group_id": group_id,
                                    "run_id": state["run_id"],
                                    "alias": model["name"],
                                    "variant": variant.name,
                                    "cohort": cohort,
                                    "script": script,
                                    "document_type": category,
                                    "engine": actual["engine"],
                                    "model_id": actual["model_id"],
                                    "model_version": actual["model_version"],
                                    "engine_version": actual["engine_version"],
                                    "status": panel["status"],
                                    "units_total": panel["units_total"],
                                    "units_evaluated": panel["units_evaluated"],
                                    **metric_columns(panel["metrics"]),
                                }
                            )
                    execution_rows.extend(
                        {
                            "run_id": state["run_id"],
                            "alias": model["name"],
                            "variant": variant.name,
                            "cohort": cohort,
                            "model_version": actual["model_version"],
                            **e,
                            "runtime_seconds": e["runtime"]["seconds"],
                        }
                        for e in executions
                    )
    report = {
        "schema_version": "1.0",
        "status": "EVALUATED"
        if any(r["status"] == "EVALUATED" for r in all_rows)
        else "NOT_EVALUATED",
        "created_at": datetime.now(UTC).isoformat(),
        "configuration": plan.evaluation.model_dump(mode="json"),
        "config_sha256": digest_json(plan.evaluation.model_dump(mode="json")),
        "input_errors": input_errors,
        "models": report_models,
        "units": all_rows,
        "reference_errors": reference_errors,
        "dataset_pages_total": len(state["inputs"]["manifest"]["samples"]),
        "paired_comparisons": paired_comparisons(report_models, all_rows),
        "quality_comparisons": paired_comparisons(report_models, all_rows, include_coverage=True),
        "run_id": state["run_id"],
        "mode": state["mode"],
        "execution_kind": state["execution_kind"],
        "notice": "Synthetic fixture scores are interface checks, never OCR accuracy on historical documents",
        "versions": state["environment"]["packages"],
        "summary": summary_rows,
    }
    export_report(report, store.root / "evaluation", markdown=True)
    store.write("summary.json", summary_rows)
    columns = [
        "run_id",
        "group_id",
        "alias",
        "variant",
        "cohort",
        "script",
        "document_type",
        "engine",
        "model_id",
        "model_version",
        "engine_version",
        "status",
        "units_total",
        "units_evaluated",
        *metric_columns(None),
    ]
    store.write_text("summary.csv", csv_text(summary_rows, columns))
    store.write_text(
        "executions.csv",
        csv_text(
            execution_rows,
            [
                "run_id",
                "alias",
                "variant",
                "cohort",
                "model_version",
                "image_id",
                "unit",
                "status",
                "runtime_seconds",
                "resources",
                "errors",
                "result_path",
                "result_sha256",
            ],
        ),
    )
    markdown = [
        f"# Benchmark {state['run_id']}",
        "",
        f"Mode: {state['mode']}; quality: {report['status']}; {report['execution_kind']}",
        "",
        report["notice"],
        "",
        "Separate printed/handwritten panels; mixed/unknown are not reassigned.",
        "",
        "| Model / variant | Cohort | Script | Document | Status | CER | WER |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in summary_rows:
        cer, wer = row["diplomatic_cer_rate"], row["diplomatic_wer_rate"]
        markdown.append(
            f"| {row['alias']} / {row['variant']} | {row['cohort']} | {row['script']} | {row['document_type']} | {row['status']} | {cer if cer is not None else '—'} | {wer if wer is not None else '—'} |"
        )
    markdown.extend(
        [
            "",
            "Rates are ratios, not percentages; blanks mean unavailable. Full diplomatic/soft counts are in summary.csv and evaluation/report.json.",
            "Execution errors, environment and total duration: run.json. Per-unit timing/errors: executions.csv.",
        ]
    )
    store.write_text("summary.md", "\n".join(markdown) + "\n\n" + quality_markdown(report))
