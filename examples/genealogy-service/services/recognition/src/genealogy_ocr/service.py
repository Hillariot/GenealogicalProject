"""Manual model selection and one opt-in fallback on an explicit technical failure."""

import logging
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from genealogy_ocr.adapters import run_ocr
from genealogy_ocr.contracts import (
    Attempt,
    Profile,
    RecognitionOutcome,
    RecognitionRequest,
    SourceSnapshot,
    classify_result,
)
from genealogy_ocr.data import Result, Sample, digest_json, load_sample, validate_result
from genealogy_ocr.local import safe_path

LOGGER = logging.getLogger(__name__)


def failed(sample, profile, code, message, seconds) -> Result:
    return Result(
        schema_version="1.0",
        engine=profile.adapter.engine,
        model_id=profile.adapter.model_id,
        model_version="unavailable",
        image_id=sample.image_id,
        image_sha256=sample.image.sha256,
        synthetic=sample.synthetic,
        recognized_text=None,
        regions=[],
        runtime={"seconds": seconds, "includes_model_loading": True},
        device={
            "kind": "cpu" if profile.adapter.device == "cpu" else "cuda",
            "name": profile.adapter.device,
        },
        configuration={
            "adapter": profile.adapter.model_dump(mode="json"),
            "runtime_note": "No complete adapter result returned",
        },
        status="failed",
        errors=[{"code": code, "message": message[:4000] or code}],
    )


class RecognitionService:
    """Synchronous worker boundary. Trusted server-side catalog; no HTTP, queue or DB."""

    def __init__(
        self,
        benchmark_root: Path,
        weights_root: Path,
        catalog: dict[str, Profile],
        executor=None,
        *,
        segment_lines: bool = False,
    ):
        self.benchmark_root = benchmark_root.resolve()
        self.weights_root = weights_root.resolve()
        self.catalog = {
            k: Profile.model_validate_json(v.model_dump_json()) for k, v in catalog.items()
        }
        if segment_lines and executor is not None:
            raise ValueError("Automatic line segmentation requires the built-in executor")
        self.executor = executor or run_ocr
        self.segment_lines = segment_lines

    def recognize(self, request: RecognitionRequest) -> RecognitionOutcome:
        """Legacy registered-Sample entry point; no implicit registration or approval."""
        request = RecognitionRequest.model_validate_json(request.model_dump_json())
        sample = load_sample(
            safe_path(self.benchmark_root, request.sample_path), self.benchmark_root
        )
        if request.sample_path != f"samples/{sample.document_type}/{sample.image_id}.json":
            raise ValueError("Canonical sample path required")
        return self.recognize_sample(request, sample)

    def recognize_sample(self, request: RecognitionRequest, sample: Sample) -> RecognitionOutcome:
        """Run a validated in-memory source; original image is still checked by the adapter."""
        request = RecognitionRequest.model_validate_json(request.model_dump_json())
        names = [request.model, *([request.fallback_model] if request.allow_fallback else [])]
        if any(name not in self.catalog for name in names):
            raise ValueError("Unknown requested model profile")
        sample = Sample.model_validate_json(sample.model_dump_json())
        if sample.document_id is not None and sample.document_id != request.source_ids.document_id:
            raise ValueError("Document ID differs from registered sample")
        attempts = []
        for index, name in enumerate(names):
            profile = Profile.model_validate_json(self.catalog[name].model_dump_json())
            started = time.perf_counter()
            # Every executor receives copies; a failed backend cannot mutate fallback input/config.
            try:
                # The built-in adapter verifies hashes before loading/invoking a model.
                # Custom executors retain their four-argument API and post-result validation.
                options = (
                    {"expected_model_version": profile.expected_model_version}
                    if self.executor is run_ocr
                    else {}
                )
                if self.segment_lines:
                    options["segment_lines"] = True
                raw = self.executor(
                    sample.model_copy(deep=True),
                    self.benchmark_root,
                    profile.adapter.model_copy(deep=True),
                    self.weights_root,
                    **options,
                )
            except Exception as exc:
                code = (
                    "timeout" if isinstance(exc, subprocess.TimeoutExpired) else type(exc).__name__
                )
                raw = failed(sample, profile, code, str(exc), time.perf_counter() - started)
            try:
                raw = Result.model_validate_json(raw.model_dump_json())
                validate_result(raw, sample)
                if (
                    raw.engine != profile.adapter.engine
                    or raw.model_id != profile.adapter.model_id
                    or raw.device.name != profile.adapter.device
                    or raw.device.kind != ("cpu" if profile.adapter.device == "cpu" else "cuda")
                ):
                    raise ValueError("Adapter engine/model/device differs from trusted profile")
            except Exception as exc:
                raw = failed(
                    sample,
                    profile,
                    "adapter_contract_violation",
                    str(exc),
                    time.perf_counter() - started,
                )
            kind = classify_result(raw)
            acceptance_error = None
            if (
                profile.expected_model_version is not None
                and raw.status != "failed"
                and raw.model_version != profile.expected_model_version
            ):
                # Preserve the exact original result; block its selection as a completed recognition.
                kind = "input_or_contract_failure"
                acceptance_error = {
                    "code": "MODEL_VERSION_MISMATCH",
                    "message": f"Expected {profile.expected_model_version}, got {raw.model_version}",
                }
            attempt = Attempt(
                attempt_id="attempt-" + uuid4().hex,
                profile=name,
                profile_configuration=profile,
                trigger="manual_selection" if index == 0 else "fallback_after_technical_failure",
                failure_kind=kind,
                result=raw,
                result_sha256=digest_json(raw.model_dump(mode="json")),
                acceptance_error=acceptance_error,
            )
            attempts.append(attempt)
            LOGGER.info(
                "recognition processing=%s profile=%s status=%s kind=%s",
                request.processing_id,
                name,
                raw.status,
                kind,
            )
            if kind != "technical_failure":
                break
        selected = attempts[-1]
        return RecognitionOutcome(
            processing_id=request.processing_id,
            request=request,
            source=SourceSnapshot(
                ids=request.source_ids,
                image_id=sample.image_id,
                synthetic=sample.synthetic,
                image=sample.image,
                source=sample.source,
                document_type=sample.document_type,
                script=sample.script,
            ),
            created_at=datetime.now(UTC),
            status="failed"
            if selected.acceptance_error
            else {"success": "completed", "partial": "partial", "failed": "failed"}[
                selected.result.status
            ],
            selected_attempt_id=selected.attempt_id,
            attempts=attempts,
        )


def processing_job_view(outcome: RecognitionOutcome) -> dict:
    """Read-only proposal matching existing ProcessingJob 1.0.0; writes nothing."""
    outcome = RecognitionOutcome.model_validate_json(outcome.model_dump_json())
    selected = outcome.attempts[-1]
    errors = [selected.acceptance_error] if selected.acceptance_error else selected.result.errors
    message = "; ".join(f"{e.code}: {e.message}" for e in errors)
    if outcome.status == "partial":
        message = "PARTIAL_RESULT_REQUIRES_REVIEW; " + message
    return {
        "id": outcome.processing_id,
        "kind": "recognition",
        "status": "completed" if outcome.status == "completed" else "failed",
        "input_ids": [outcome.source.ids.page_id],
        "result_ids": [a.attempt_id for a in outcome.attempts],
        "error": None if outcome.status == "completed" else message,
    }
