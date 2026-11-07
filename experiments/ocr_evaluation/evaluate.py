"""JiWER scoring and coverage reports for the canonical OCR benchmark contracts."""

import csv
import hashlib
import importlib.metadata
import io
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import jiwer
from pydantic import Field, model_validator

from devbridge.config import Identifier, Model
from devbridge.storage import LocalStorage
from tests.ocr_benchmark.benchmark import (
    Result,
    Sample,
    digest_file,
    digest_json,
    load_sample,
    reference_digest,
    validate_result,
)


class SoftNormalization(Model):
    unicode_nfc: bool = True
    line_endings: bool = True
    collapse_whitespace: bool = True
    strip_edges: bool = True

    def apply(self, text: str) -> str:
        if self.unicode_nfc:
            text = unicodedata.normalize("NFC", text)
        if self.line_endings:
            text = text.replace("\r\n", "\n").replace("\r", "\n")
        if self.collapse_whitespace:
            text = re.sub(r"\s+", " ", text)
        return text.strip() if self.strip_edges else text


class RegionMatch(Model):
    image_id: Identifier
    reference_region_id: Identifier
    prediction_region_id: Identifier


class EvaluationConfig(Model):
    schema_version: Literal["1.0"] = "1.0"
    track: Literal["page", "regions"] = "page"
    include_synthetic: bool = False
    soft_enabled: bool = True
    normalization: SoftNormalization = Field(default_factory=SoftNormalization)
    region_matches: list[RegionMatch] = Field(default_factory=list)

    @model_validator(mode="after")
    def one_to_one(self):
        for field in ["reference_region_id", "prediction_region_id"]:
            keys = [(m.image_id, getattr(m, field)) for m in self.region_matches]
            if len(keys) != len(set(keys)):
                raise ValueError("Region mappings must be one-to-one within an image")
        return self


# JiWER defaults strip edges for CER: use only the library's character reduction.
CHARACTERS = jiwer.ReduceToListOfListOfChars()
# Word segmentation is explicit: all Unicode whitespace separates tokens; no case/punctuation rewrite.
WORDS = jiwer.Compose([jiwer.SubstituteRegexes({r"\s+": " "}), jiwer.ReduceToListOfListOfWords()])


def counts(output) -> dict:
    substitutions, deletions, insertions = output.substitutions, output.deletions, output.insertions
    length = output.hits + substitutions + deletions
    errors = substitutions + deletions + insertions
    return {
        "substitutions": substitutions,
        "deletions": deletions,
        "insertions": insertions,
        "reference_length": length,
        "errors": errors,
        "rate": errors / length if length else None,
        "status": "DEFINED" if length else "UNDEFINED_EMPTY_REFERENCE",
    }


def score_text(reference: str, hypothesis: str) -> dict:
    """No handwritten edit distance: both alignments are computed by JiWER/RapidFuzz."""
    characters = jiwer.process_characters(
        reference, hypothesis, reference_transform=CHARACTERS, hypothesis_transform=CHARACTERS
    )
    words = jiwer.process_words(
        reference, hypothesis, reference_transform=WORDS, hypothesis_transform=WORDS
    )
    return {"cer": counts(characters), "wer": counts(words)}


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def alignment(sample: Sample, result: Result | None, config: EvaluationConfig) -> dict:
    predictions = {} if result is None else {r.region_id: r for r in result.regions}
    explicit = {
        m.reference_region_id: m.prediction_region_id
        for m in config.region_matches
        if m.image_id == sample.image_id
    }
    matches, problems, consumed = {}, {}, set()
    target_counts = Counter(explicit.get(r.region_id, r.region_id) for r in sample.regions)
    for region in sample.regions:
        target = explicit.get(region.region_id, region.region_id)
        prediction = predictions.get(target)
        reasons = []
        if target_counts[target] > 1:
            reasons.append("AMBIGUOUS_REGION_MAPPING")
        if prediction is None:
            reasons.append("MISSING_REGION_OR_EXPLICIT_MAPPING")
        else:
            consumed.add(target)
            if prediction.bbox != region.bbox:
                reasons.append("REGION_BOUNDARIES_DIFFER")
            if prediction.reading_order != region.reading_order:
                reasons.append("READING_ORDER_DIFFERS")
        if reasons:
            problems[region.region_id] = reasons
        else:
            matches[region.region_id] = prediction
    extras = sorted(set(predictions) - consumed)
    unknown = sorted(set(explicit) - {r.region_id for r in sample.regions})
    return {
        "matches": matches,
        "problems": problems,
        "unmatched_predictions": extras,
        "unknown_reference_mappings": unknown,
    }


def compare(
    sample: Sample,
    result: Result | None,
    config: EvaluationConfig,
    unavailable_reason: str | None = None,
) -> tuple[list[dict], dict]:
    sample = Sample.model_validate_json(sample.model_dump_json())
    if result is not None:
        result = Result.model_validate_json(result.model_dump_json())
        validate_result(result, sample)
    layout = alignment(sample, result, config)
    common_limits = []
    if layout["unmatched_predictions"]:
        common_limits.append("UNMATCHED_PREDICTION_REGIONS")
    if layout["unknown_reference_mappings"]:
        common_limits.append("UNKNOWN_REFERENCE_MAPPING")
    targets = (
        [("page", sample.transcript, None)]
        if config.track == "page"
        else [
            (r.region_id, r.transcript, r)
            for r in sorted(sample.regions, key=lambda r: r.reading_order)
        ]
    )
    rows = []
    for unit_id, transcript, region in targets:
        reasons = []
        limits = list(common_limits)
        if transcript.status != "approved":
            reasons.append("REFERENCE_NOT_APPROVED")
        if unavailable_reason:
            reasons.append(unavailable_reason)
        elif result is None:
            reasons.append("MISSING_RESULT")
        elif result.status != "success":
            reasons.append("EXECUTION_" + result.status.upper())
        if region is None:
            hypothesis = None if result is None else result.recognized_text
            if sample.regions and layout["problems"]:
                limits.append("PAGE_SCORE_DOES_NOT_VALIDATE_REGION_LAYOUT")
        else:
            reasons.extend(layout["problems"].get(unit_id, []))
            prediction = layout["matches"].get(unit_id)
            hypothesis = None if prediction is None else prediction.recognized_text
        row = {
            "image_id": sample.image_id,
            "document_type": sample.document_type,
            "synthetic": sample.synthetic,
            "track": config.track,
            "unit_id": unit_id,
            "reference_status": transcript.status,
            "status": "NOT_EVALUATED",
            "reasons": sorted(set(reasons)),
            "limitations": limits,
            "metrics": None,
            "reference_sha256": reference_digest(sample, region)
            if transcript.status == "approved"
            else None,
            "hypothesis_sha256": None if hypothesis is None else text_digest(hypothesis),
        }
        if not reasons:
            metrics = {"diplomatic": score_text(transcript.original_text, hypothesis), "soft": None}
            if config.soft_enabled:
                metrics["soft"] = score_text(
                    config.normalization.apply(transcript.original_text),
                    config.normalization.apply(hypothesis),
                )
            row.update(status="EVALUATED", metrics=metrics)
        rows.append(row)
    layout.pop("matches")
    return rows, layout


def aggregate(rows: list[dict]) -> dict:
    scored = [r for r in rows if r["status"] == "EVALUATED"]
    approved = sum(r["reference_status"] == "approved" for r in rows)
    summary = {
        "status": "EVALUATED" if scored else "NOT_EVALUATED",
        "units_total": len(rows),
        "approved_units": approved,
        "units_evaluated": len(scored),
        "approved_units_not_evaluated": approved - len(scored),
        "comparison_complete": bool(scored)
        and approved == len(scored)
        and not any(r["limitations"] for r in scored),
        "not_evaluated_reasons": dict(Counter(reason for r in rows for reason in r["reasons"])),
        "metrics": None,
    }
    if not scored:
        return summary
    modes = {}
    for mode in ["diplomatic", "soft"]:
        available = [r["metrics"][mode] for r in scored if r["metrics"][mode] is not None]
        if not available:
            modes[mode] = None
            continue
        metrics = {}
        for metric in ["cer", "wer"]:
            totals = {
                key: sum(r[metric][key] for r in available)
                for key in [
                    "substitutions",
                    "deletions",
                    "insertions",
                    "reference_length",
                    "errors",
                ]
            }
            length = totals["reference_length"]
            totals.update(
                rate=totals["errors"] / length if length else None,
                status="DEFINED" if length else "UNDEFINED_EMPTY_REFERENCE",
            )
            metrics[metric] = totals
        modes[mode] = metrics
    summary["metrics"] = modes
    return summary


OUTPUT_CONFIG_KEYS = {
    "observations",
    "diagnostics",
    "effective_input_sha256",
    "resources",
    "engine_version",
    "runtime_versions",
    "confidence_scale",
    "executable_sha256",
}


def model_identity(result: Result, run_id: str) -> dict:
    config = {k: v for k, v in result.configuration.items() if k not in OUTPUT_CONFIG_KEYS}
    return {
        "run_id": run_id,
        "engine": result.engine,
        "model_id": result.model_id,
        "model_version": result.model_version,
        "engine_version": result.configuration.get("engine_version", "unavailable"),
        "device": result.device.model_dump(mode="json"),
        "configuration": config,
        "configuration_sha256": digest_json(config),
        "cohort": "synthetic" if result.synthetic else "real",
    }


def resource_summary(records: list[dict]) -> dict:
    summary = {}
    for key in ["peak_rss_bytes", "peak_vram_bytes", "cpu_seconds"]:
        values = []
        for record in records:
            resources = record["resources"]
            value = resources.get(key) if isinstance(resources, dict) else None
            if (
                type(value) in {int, float}
                and (type(value) is int or math.isfinite(value))
                and value >= 0
            ):
                values.append(value)
        summary[key] = {
            "value": (sum(values) if key == "cpu_seconds" else max(values)) if values else None,
            "measured_results": len(values),
        }
    return summary


def reject_nonfinite(value: str):
    raise ValueError(f"Non-finite JSON number is not a valid measurement: {value}")


def evaluate_dataset(root: Path, runs: list[Path], config: EvaluationConfig) -> dict:
    root = root.resolve()
    if not (root / "samples").is_dir():
        raise ValueError("Canonical benchmark samples directory is missing")
    samples, sample_hashes = {}, {}
    for path in sorted((root / "samples").glob("*/*.json")):
        if not path.resolve().is_relative_to(root):
            raise ValueError("Sample path escapes benchmark root")
        sample = load_sample(path, root)
        if path.stem != sample.image_id or path.parent.name != sample.document_type:
            raise ValueError("Sample path/category/image_id mismatch")
        if sample.image_id in samples:
            raise ValueError("Duplicate registered image_id")
        samples[sample.image_id] = sample
        sample_hashes[sample.image_id] = digest_file(path)
    groups, input_errors, provenance = {}, [], []
    for index, run in enumerate(runs):
        run = run.resolve()
        if not run.exists():
            raise FileNotFoundError(run)
        run_id = f"{index:03d}:{run.name}"
        files = [run] if run.is_file() else sorted(run.glob("*.json"))
        if not files:
            input_errors.append(
                {"path": str(run), "code": "NO_RESULTS", "message": "No direct result JSON files"}
            )
        for path in files:
            try:
                if run.is_dir() and not path.resolve().is_relative_to(run):
                    raise ValueError("Result path escapes run directory")
                result = Result.model_validate(
                    json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_nonfinite)
                )
                sample = samples.get(result.image_id)
                if sample is None:
                    raise ValueError("Result refers to an unregistered image")
                validate_result(result, sample)
                provenance.append({"path": str(path), "sha256": digest_file(path)})
                if sample.synthetic and not config.include_synthetic:
                    continue
                identity = model_identity(result, run_id)
                group_id = digest_json(identity)
                group = groups.setdefault(
                    group_id, {"identity": identity, "by_image": defaultdict(list)}
                )
                group["by_image"][result.image_id].append((result, path))
            except (ValueError, OSError) as exc:
                input_errors.append(
                    {"path": str(path), "code": type(exc).__name__, "message": str(exc)}
                )
    models, all_rows = [], []
    for group_id, group in sorted(groups.items()):
        identity = group["identity"]
        rows, pages, execution_records = [], [], []
        for sample in samples.values():
            if sample.synthetic != (identity["cohort"] == "synthetic"):
                continue
            candidates = group["by_image"].get(sample.image_id, [])
            reason = "DUPLICATE_RESULT" if len(candidates) > 1 else None
            result = candidates[0][0] if len(candidates) == 1 else None
            compared, layout = compare(sample, result, config, reason)
            for row in compared:
                row.update(
                    model_group_id=group_id,
                    run_id=identity["run_id"],
                    engine=identity["engine"],
                    model_id=identity["model_id"],
                    model_version=identity["model_version"],
                )
            rows.extend(compared)
            pages.append(
                {
                    "image_id": sample.image_id,
                    "document_type": sample.document_type,
                    "sample_sha256": sample_hashes[sample.image_id],
                    "alignment": layout,
                    "summary": aggregate(compared),
                }
            )
            for candidate, path in candidates:
                execution_records.append(
                    {
                        "image_id": sample.image_id,
                        "result_path": str(path),
                        "result_sha256": digest_file(path),
                        "status": candidate.status,
                        "runtime": candidate.runtime.model_dump(mode="json"),
                        "resources": candidate.configuration.get("resources"),
                        "errors": [e.model_dump(mode="json") for e in candidate.errors],
                        "engine_version": candidate.configuration.get(
                            "engine_version", "unavailable"
                        ),
                        "runtime_versions": candidate.configuration.get("runtime_versions"),
                    }
                )
        by_type = {
            category: aggregate([r for r in rows if r["document_type"] == category])
            for category in ["newspaper", "metric_book", "revision_list"]
        }
        models.append(
            {
                "group_id": group_id,
                **identity,
                "summary": aggregate(rows),
                "by_document_type": by_type,
                "pages": pages,
                "executions": execution_records,
                "runtime_seconds_total": sum(r["runtime"]["seconds"] for r in execution_records),
                "resources": resource_summary(execution_records),
            }
        )
        all_rows.extend(rows)
    return {
        "schema_version": "1.0",
        "status": "EVALUATED"
        if any(r["status"] == "EVALUATED" for r in all_rows)
        else "NOT_EVALUATED",
        "created_at": datetime.now(UTC).isoformat(),
        "configuration": config.model_dump(mode="json"),
        "config_sha256": digest_json(config.model_dump(mode="json")),
        "versions": {name: importlib.metadata.version(name) for name in ["jiwer", "rapidfuzz"]},
        "implementation_sha256": digest_file(Path(__file__)),
        "samples_sha256": sample_hashes,
        "results_provenance": provenance,
        "input_errors": input_errors,
        "models": models,
        "units": all_rows,
        "not_evaluated_explanation": "No comparable approved units in the selected cohort/track"
        if not any(r["status"] == "EVALUATED" for r in all_rows)
        else None,
    }


def metric_columns(metrics: dict | None) -> dict:
    columns = {}
    for mode in ["diplomatic", "soft"]:
        for metric in ["cer", "wer"]:
            values = metrics.get(mode) if metrics else None
            values = values[metric] if values else None
            for key in [
                "rate",
                "errors",
                "reference_length",
                "substitutions",
                "deletions",
                "insertions",
            ]:
                columns[f"{mode}_{metric}_{key}"] = None if values is None else values[key]
    return columns


def csv_text(rows: list[dict], columns: list[str]) -> str:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                key: json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list))
                else value
                for key, value in row.items()
            }
        )
    return stream.getvalue()


def export_report(report: dict, output: Path):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    store.write("report.json", report)
    metrics = list(metric_columns(None))
    unit_fields = [
        "model_group_id",
        "run_id",
        "engine",
        "model_id",
        "model_version",
        "image_id",
        "document_type",
        "synthetic",
        "track",
        "unit_id",
        "reference_status",
        "status",
        "reasons",
        "limitations",
        "reference_sha256",
        "hypothesis_sha256",
        *metrics,
    ]
    unit_rows = [{**r, **metric_columns(r["metrics"])} for r in report["units"]]
    store.write_text("units.csv", csv_text(unit_rows, unit_fields))
    aggregates, executions = [], []
    for model in report["models"]:
        identity = {
            key: model[key]
            for key in [
                "group_id",
                "run_id",
                "engine",
                "model_id",
                "model_version",
                "engine_version",
                "cohort",
            ]
        }
        for category, summary in [
            ("__all__", model["summary"]),
            *model["by_document_type"].items(),
        ]:
            aggregates.append(
                {
                    **identity,
                    "document_type": category,
                    **summary,
                    **metric_columns(summary["metrics"]),
                }
            )
        executions.extend(
            {
                **identity,
                **record,
                "runtime_seconds": record["runtime"]["seconds"],
                "includes_model_loading": record["runtime"]["includes_model_loading"],
            }
            for record in model["executions"]
        )
    identity_fields = [
        "group_id",
        "run_id",
        "engine",
        "model_id",
        "model_version",
        "engine_version",
        "cohort",
    ]
    store.write_text(
        "aggregates.csv",
        csv_text(
            aggregates,
            [
                *identity_fields,
                "document_type",
                "status",
                "units_total",
                "approved_units",
                "units_evaluated",
                "approved_units_not_evaluated",
                "comparison_complete",
                "not_evaluated_reasons",
                *metrics,
            ],
        ),
    )
    store.write_text(
        "executions.csv",
        csv_text(
            executions,
            [
                *identity_fields,
                "image_id",
                "result_path",
                "result_sha256",
                "status",
                "runtime_seconds",
                "includes_model_loading",
                "resources",
                "errors",
                "runtime_versions",
            ],
        ),
    )
