"""Sequential composition only: processing, recognition and metrics belong to existing tools."""

import hashlib
import importlib.metadata
import json
import logging
import platform
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from devbridge.config import Identifier, Model, safe_path
from devbridge.storage import LocalStorage
from experiments.image_preparation.prepare import Batch, Page, Region, prepare
from experiments.ocr_adapters.adapters import run_ocr
from experiments.ocr_benchmark.config import Manifest, Plan
from experiments.ocr_benchmark.reporting import report_and_export
from experiments.ocr_evaluation.evaluate import evaluate_dataset, export_report
from experiments.ocr_evaluation.markdown import quality_markdown
from experiments.ocr_evaluation.references import read_reference, verify_image
from tests.ocr_benchmark.benchmark import Result, Sample, digest_file, digest_json

LOGGER = logging.getLogger(__name__)
MISSING = {"status": "missing_reference", "original_text": None}


class RunId(Model):
    value: Identifier


def environment(root: Path) -> dict:
    data_root = root
    root = Path(__file__).resolve().parents[2]
    versions = {}
    for name in [
        "devbridge",
        "pydantic",
        "Pillow",
        "opencv-python-headless",
        "numpy",
        "jiwer",
        "rapidfuzz",
        "torch",
        "torchvision",
        "transformers",
        "paddleocr",
        "easyocr",
    ]:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    git = {}
    for name, arguments in [("sha", ["rev-parse", "HEAD"]), ("dirty", ["status", "--porcelain"])]:
        try:
            text = subprocess.run(
                ["git", *arguments],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
                shell=False,
            ).stdout.strip()
            git[name] = bool(text) if name == "dirty" else text
        except (OSError, subprocess.SubprocessError):
            git[name] = None
    files = [
        *sorted((root / "experiments").glob("**/*.py")),
        *sorted((root / "src").glob("**/*.py")),
        root / "tests/ocr_benchmark/benchmark.py",
    ]
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "packages": versions,
        "installed_distributions": {
            d.metadata["Name"]: d.version
            for d in importlib.metadata.distributions()
            if d.metadata["Name"]
        },
        "data_root": str(data_root),
        "git": git,
        "code_sha256": {
            p.relative_to(root).as_posix(): digest_file(p) for p in files if p.is_file()
        },
        "resources": {"peak_rss_bytes": None, "peak_vram_bytes": None},
        "resource_note": "Memory is not measured or capped; sequential jobs and worker timeouts only",
    }


def selected_samples(root: Path, plan: Plan) -> tuple[list[Sample], dict]:
    dataset = safe_path(root, plan.dataset_root)
    manifest_path = safe_path(dataset, plan.manifest)
    manifest = Manifest.model_validate_json(manifest_path.read_text(encoding="utf-8-sig"))
    if len(manifest.samples) > plan.limits.max_samples:
        raise ValueError("Manifest exceeds max_samples")
    samples, hashes, reference_errors, ids = [], {}, [], set()
    for relative in manifest.samples:
        path = safe_path(dataset, relative)
        sample, checksum, issue = read_reference(path, relative)
        image_id = path.stem
        if image_id in ids:
            raise ValueError("Duplicate image ID")
        ids.add(image_id)
        if issue:
            reference_errors.append(issue)
        if sample is None:
            continue
        verify_image(dataset, sample)
        if relative != f"samples/{sample.document_type}/{sample.image_id}.json":
            raise ValueError("Manifest must select canonical samples/CATEGORY/IMAGE_ID.json")
        if sample.image_id in hashes:
            raise ValueError("Duplicate image ID")
        if sample.image.path.startswith("samples/"):
            raise ValueError("Image path collides with reserved snapshot samples directory")
        image = safe_path(dataset, sample.image.path)
        if image.stat().st_size > plan.preparation.max_input_bytes:
            raise ValueError("Source exceeds max_input_bytes")
        if sample.image.width * sample.image.height > plan.preparation.max_pixels:
            raise ValueError("Source exceeds max_pixels")
        hashes[sample.image_id] = {
            "sample_sha256": checksum,
            "image_sha256": sample.image.sha256,
        }
        samples.append(sample)
    return samples, {
        "manifest": manifest.model_dump(),
        "manifest_sha256": digest_file(manifest_path),
        "samples": hashes,
        "reference_errors": reference_errors,
    }


def snapshot_samples(
    store: LocalStorage, root: Path, plan: Plan, samples: list[Sample], provenance: dict
):
    for sample in samples:
        raw = safe_path(safe_path(root, plan.dataset_root), sample.image.path).read_bytes()
        # Detect replacement between preflight validation and snapshot.
        if hashlib.sha256(raw).hexdigest() != sample.image.sha256:
            raise ValueError("Source changed while taking input snapshot")
        store.write_bytes("inputs/" + sample.image.path, raw)
        key = f"samples/{sample.document_type}/{sample.image_id}.json"
        reference_bytes = safe_path(safe_path(root, plan.dataset_root), key).read_bytes()
        if (
            hashlib.sha256(reference_bytes).hexdigest()
            != provenance["samples"][sample.image_id]["sample_sha256"]
        ):
            raise ValueError("Reference changed while taking input snapshot")
        store.write_bytes("inputs/" + key, reference_bytes)
    for issue in provenance.get("reference_errors", []):
        if issue["excluded"]:
            try:
                raw = safe_path(safe_path(root, plan.dataset_root), issue["path"]).read_bytes()
            except OSError:
                continue
            if issue["sample_sha256"] is None:
                continue
            if hashlib.sha256(raw).hexdigest() != issue["sample_sha256"]:
                raise ValueError("Invalid reference changed while taking input snapshot")
            store.write_bytes("inputs/" + issue["path"], raw)


def empty_result(sample: Sample, engine: str, version: str, code: str) -> Result:
    return Result(
        schema_version="1.0",
        engine=engine,
        model_id=engine,
        model_version=version,
        image_id=sample.image_id,
        image_sha256=sample.image.sha256,
        synthetic=sample.synthetic,
        recognized_text=None,
        regions=[],
        runtime={"seconds": 0, "includes_model_loading": False},
        device={"kind": "cpu", "name": "no model executed"},
        configuration={},
        status="failed",
        errors=[{"code": code, "message": code}],
    )


def smoke_result(sample: Sample, prediction: str | None, version: str) -> Result:
    result = empty_result(sample, "synthetic-stub", version, "SMOKE_NO_INFERENCE")
    if sample.synthetic and prediction is not None:
        result = result.model_copy(
            update={"recognized_text": prediction, "status": "success", "errors": []}
        )
    result.configuration = {"execution_kind": "SMOKE_FIXTURE_ONLY", "engine_version": "fixture-v1"}
    return result


def projection(original: Sample, raw: Result, record: dict) -> Result:
    """Explicit comparison view, never a replacement for the canonical raw model result."""
    data = raw.model_dump(mode="json")
    data.update(
        image_id=original.image_id, image_sha256=original.image.sha256, synthetic=original.synthetic
    )
    region_id = record["unit"]
    if region_id != "page":
        region = next(r for r in original.regions if r.region_id == region_id)
        data["regions"] = (
            []
            if raw.status == "failed"
            else [
                {
                    "region_id": region.region_id,
                    "bbox": region.bbox,
                    "reading_order": region.reading_order,
                    "recognized_text": raw.recognized_text,
                }
            ]
        )
    elif not record["geometry_unchanged"]:
        data["regions"] = []
    data["configuration"] = {
        **data["configuration"],
        "comparison_view": {
            "raw_image_id": raw.image_id,
            "raw_image_sha256": raw.image_sha256,
            "source_image_id": original.image_id,
            "source_image_sha256": original.image.sha256,
            "unit": region_id,
            "preparation_metadata": record["metadata_path"],
            "geometry_policy": "manual target ROI, not engine boxes"
            if region_id != "page"
            else "native boxes retained only without geometric change",
        },
    }
    return Result.model_validate(data)


def execute(
    root: Path, store: LocalStorage, plan: Plan, samples: list[Sample], mode: str, started: float
) -> tuple[list, list, list]:
    models = (
        [{"name": "smoke-fixture", "adapter": None, "expected_model_version": None}]
        if mode == "smoke"
        else [m.model_dump(mode="json") for m in plan.models]
    )
    predictions, fixture_version = {}, "fixture:none"
    if mode == "smoke" and plan.smoke_predictions:
        file = safe_path(root, plan.smoke_predictions)
        predictions = json.loads(file.read_text(encoding="utf-8"))
        fixture_version = "sha256:" + digest_file(file)
        if not isinstance(predictions, dict):
            raise ValueError("Smoke predictions must be an image_id/object mapping")
        for sample in samples:
            if not sample.synthetic and sample.image_id in predictions:
                raise ValueError("Smoke predictions are forbidden for real samples")
        store.write("smoke_predictions.json", predictions)
    pages = [
        Page(
            image_id=s.image_id,
            path=s.image.path,
            expected_sha256=s.image.sha256,
            regions=[
                Region(region_id=r.region_id, bbox=r.bbox, reading_order=r.reading_order)
                for r in s.regions
            ]
            if plan.target == "regions"
            else [],
        )
        for s in samples
    ]
    prepared = (
        prepare(
            Batch(pages=pages), plan.preparation, store.root / "inputs", store.root / "prepared"
        )
        if pages
        else {"pages": []}
    )
    errors = [
        {"stage": "prepare", "image_id": p["image_id"], **e}
        for p in prepared["pages"]
        for e in p["errors"]
    ]
    records = []
    by_id = {s.image_id: s for s in samples}
    for page in prepared["pages"]:
        original = by_id[page["image_id"]]
        for artifact in page["artifacts"]:
            metadata_path = "prepared/" + artifact
            metadata = store.read(metadata_path)
            if (metadata["source"]["width"], metadata["source"]["height"]) != (
                original.image.width,
                original.image.height,
            ):
                raise ValueError("Decoded image dimensions differ from the registered sample")
            region = metadata["region"]
            if (plan.target == "page") != (region is None):
                continue
            unit = "page" if region is None else region["region_id"]
            variant = metadata["variant"]
            data = original.model_dump(mode="json")
            data.update(
                image_id="derived-"
                + digest_json(
                    {"image": original.image_id, "variant": variant["name"], "unit": unit}
                )[:32],
                image={**metadata["output"], "path": "prepared/" + metadata["output"]["path"]},
                transcript=MISSING,
                regions=[],
            )
            derived = Sample.model_validate(data)
            key = f"{original.image_id}/{variant['name']}/{unit}"
            derived_path = f"derived/{key}.json"
            store.write(derived_path, derived.model_dump(mode="json"))
            for model in models:
                if time.perf_counter() - started >= plan.limits.wall_budget_seconds:
                    raw = empty_result(
                        derived, model["name"], "unavailable", "RUN_BUDGET_EXHAUSTED"
                    )
                elif mode == "smoke":
                    entry = predictions.get(original.image_id, {})
                    text = (
                        entry.get("page") if unit == "page" else entry.get("regions", {}).get(unit)
                    )
                    if text is not None and not isinstance(text, str):
                        raise ValueError("Smoke prediction must be a string")
                    raw = smoke_result(derived, text, fixture_version)
                else:
                    from experiments.ocr_adapters.adapters import EngineConfig

                    adapter = EngineConfig.model_validate(model["adapter"])
                    adapter.timeout_seconds = min(
                        adapter.timeout_seconds,
                        max(
                            0.001, plan.limits.wall_budget_seconds - (time.perf_counter() - started)
                        ),
                    )
                    raw = run_ocr(
                        derived,
                        store.root,
                        adapter,
                        safe_path(root, plan.weights_root),
                    )
                    expected = model["expected_model_version"]
                    if expected is not None and raw.model_version != expected:
                        # Keep the actual prediction independently of its eligibility for comparison.
                        store.write(
                            f"rejected_predictions/{model['name']}/{key}.json",
                            raw.model_dump(mode="json"),
                        )
                        data = raw.model_dump(mode="json")
                        data.update(
                            {
                                "status": "failed",
                                "recognized_text": None,
                                "regions": [],
                                "errors": [
                                    {
                                        "code": "MODEL_VERSION_MISMATCH",
                                        "message": f"Expected {expected}, got {raw.model_version}",
                                    }
                                ],
                            }
                        )
                        raw = Result.model_validate(data)
                result_path = f"results/{model['name']}/{key}.json"
                store.write(result_path, raw.model_dump(mode="json"))
                record = {
                    "model": model["name"],
                    "image_id": original.image_id,
                    "source_image_sha256": original.image.sha256,
                    "variant": variant["name"],
                    "unit": unit,
                    "derived_sample": derived_path,
                    "result_path": result_path,
                    "result_sha256": digest_file(safe_path(store.root, result_path)),
                    "metadata_path": metadata_path,
                    "metadata_sha256": digest_file(safe_path(store.root, metadata_path)),
                    "geometry_unchanged": region is None
                    and not variant["rotation_deg"]
                    and variant["scale"] in {None, 1},
                    "content_may_be_clipped": bool(variant["rotation_deg"]),
                    "status": raw.status,
                }
                records.append(record)
                LOGGER.info(
                    "benchmark model=%s image=%s variant=%s unit=%s status=%s",
                    model["name"],
                    original.image_id,
                    variant["name"],
                    unit,
                    raw.status,
                )
                if raw.status != "success" and not (
                    mode == "smoke" and raw.errors[0].code == "SMOKE_NO_INFERENCE"
                ):
                    errors.extend(
                        {
                            "stage": "inference",
                            "result_path": result_path,
                            **e.model_dump(mode="json"),
                        }
                        for e in raw.errors
                    )
    return records, models, errors


def plan_signature(plan: Plan) -> str:
    return digest_json(
        {k: plan.model_dump(mode="json")[k] for k in ["preparation", "models", "target"]}
    )


def run(root: Path, plan: Plan, mode: str, run_id: str | None = None) -> Path:
    plan = Plan.model_validate(plan.model_dump(mode="json"))
    if mode not in {"smoke", "inference", "evaluate"}:
        raise ValueError("Unknown benchmark mode")
    if plan.saved_results and mode != "evaluate":
        raise ValueError("saved_results is only valid for evaluate")
    root = root.resolve()
    samples, provenance = selected_samples(root, plan)
    job_count = (
        sum(1 if plan.target == "page" else len(s.regions) for s in samples)
        * len(plan.preparation.variants)
        * (1 if mode == "smoke" else len(plan.models))
    )
    if job_count > plan.limits.max_jobs:
        raise ValueError("Plan exceeds max_jobs")
    if mode == "inference" and not plan.models:
        raise ValueError("Inference requires explicit models")
    source_run, prior = None, None
    if mode == "evaluate" and not plan.saved_results:
        if plan.input_run is None:
            raise ValueError("Evaluate requires input_run or --input-run")
        source_run = safe_path(root, plan.input_run)
        prior = LocalStorage(source_run).read("run.json")
        if prior["mode"] not in {"smoke", "inference"} or prior["status"] == "running":
            raise ValueError("Input run must be a finished smoke/inference run")
        if prior["plan_signature"] != plan_signature(plan):
            raise ValueError("Models, target and preparation must match the input run")
        if set(provenance["manifest"]["samples"]) != set(
            prior["inputs"]["manifest"]["samples"]
        ) or any(
            s.image_id not in prior["inputs"]["samples"]
            or s.image.sha256 != prior["inputs"]["samples"][s.image_id]["image_sha256"]
            for s in samples
        ):
            raise ValueError("Input run image selection or checksums differ")
    run_id = RunId(
        value=run_id or "run-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8]
    ).value
    output = safe_path(safe_path(root, plan.output_root), run_id)
    # Reserve first; never delete, resume or overwrite a prior run.
    output.mkdir(parents=True, exist_ok=False)
    store = LocalStorage(output)
    started = time.perf_counter()
    state = {
        "schema_version": "1.0",
        "run_id": run_id,
        "mode": mode,
        "execution_kind": "SMOKE_FIXTURE_ONLY"
        if mode == "smoke" or (prior is not None and prior["mode"] == "smoke")
        else "INFERENCE",
        "status": "running",
        "created_at": datetime.now(UTC).isoformat(),
        "configuration": plan.model_dump(mode="json"),
        "configuration_sha256": digest_json(plan.model_dump(mode="json")),
        "plan_signature": plan_signature(plan),
        "inputs": provenance,
        "environment": environment(root),
        "records": [],
        "errors": [{"stage": "reference", **issue} for issue in provenance["reference_errors"]],
        "source_run": plan.input_run if mode == "evaluate" else None,
    }
    store.write("run.json", state)
    try:
        snapshot_samples(store, root, plan, samples, provenance)
        if plan.saved_results:
            state["execution_kind"] = "SAVED_RESULTS_NO_INFERENCE"
            report = evaluate_dataset(
                store.root / "inputs",
                [safe_path(root, value) for value in plan.saved_results],
                plan.evaluation,
                sample_paths=provenance["manifest"]["samples"],
            )
            report.update(run_id=run_id, mode=mode, execution_kind=state["execution_kind"])
            state["errors"].extend(report["input_errors"])
            state["models"] = report["models"]
            export_report(report, output / "evaluation", markdown=True)
            store.write_text("summary.md", quality_markdown(report))
            store.write(
                "summary.json",
                [{"group_id": m["group_id"], "summary": m["summary"]} for m in report["models"]],
            )
            store.write_bytes("summary.csv", (output / "evaluation/aggregates.csv").read_bytes())
            state["status"] = "partial" if state["errors"] else "success"
            return output
        if mode == "evaluate":
            records, models = prior["records"], prior["models"]
            state["errors"].extend(prior["errors"])
            state["source_run_sha256"] = digest_file(source_run / "run.json")
        else:
            source_run = output
            records, models, errors = execute(root, store, plan, samples, mode, started)
            state["errors"].extend(errors)
        state.update(records=records, models=models)
        report_and_export(store, source_run, samples, records, models, plan, state, projection)
        state["status"] = "partial" if state["errors"] else "success"
    except Exception as exc:
        state["status"] = "failed"
        state["errors"].append({"stage": "runner", "code": type(exc).__name__, "message": str(exc)})
        raise
    finally:
        state["duration_seconds"] = time.perf_counter() - started
        state["finished_at"] = datetime.now(UTC).isoformat()
        store.write("run.json", state)
    return output
