"""Proposed envelope around the existing benchmark Result, not an accepted shared contract."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from genealogy_ocr.adapters import EngineConfig
from genealogy_ocr.data import (
    Image,
    Result,
    RunError,
    Source,
    check_regions,
    digest_json,
)
from genealogy_ocr.local import Identifier, Model, relative_path

TECHNICAL_CODES = frozenset(
    {
        "timeout",
        "OCR_NODE_UNAVAILABLE",
        "LayoutUnavailable",
        "CalledProcessError",
        "RuntimeError",
        "FileNotFoundError",
        "ModuleNotFoundError",
        "ImportError",
        "OSError",
    }
)
CONTRACT_CODES = frozenset(
    {
        "ValueError",
        "ValidationError",
        "adapter_contract_violation",
        "MODEL_VERSION_MISMATCH",
        "OCR_NODE_INVALID_OUTPUT",
    }
)


def classify_result(result: Result) -> str:
    if result.status == "success":
        return "none"
    if result.status == "partial":
        return "partial_output"
    codes = {e.code for e in result.errors}
    if codes and codes <= TECHNICAL_CODES:
        return "technical_failure"
    return "input_or_contract_failure" if codes & CONTRACT_CODES else "unclassified_failure"


EntityId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SourceIds(Model):
    source_id: EntityId
    document_id: EntityId
    page_id: EntityId


class RecognitionRequest(Model):
    schema_version: Literal["0.1-experimental"] = "0.1-experimental"
    processing_id: Identifier
    sample_path: str
    source_ids: SourceIds
    model: Identifier
    fallback_model: Identifier | None = None
    allow_fallback: bool = False

    @field_validator("sample_path")
    @classmethod
    def local_path(cls, value):
        return relative_path(value)

    @model_validator(mode="after")
    def distinct_models(self):
        if self.model == self.fallback_model:
            raise ValueError("Fallback must be a distinct profile")
        if self.allow_fallback and self.fallback_model is None:
            raise ValueError("Explicit fallback profile required")
        return self


class Profile(Model):
    adapter: EngineConfig
    expected_model_version: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")


class SourceSnapshot(Model):
    ids: SourceIds
    image_id: Identifier
    synthetic: bool
    image: Image
    source: Source
    document_type: Literal["newspaper", "metric_book", "revision_list"]
    script: Literal["printed", "handwritten", "mixed", "unknown"]


FailureKind = Literal[
    "none",
    "technical_failure",
    "partial_output",
    "input_or_contract_failure",
    "unclassified_failure",
]


class Attempt(Model):
    attempt_id: Identifier
    profile: Identifier
    profile_configuration: Profile
    trigger: Literal["manual_selection", "fallback_after_technical_failure"]
    failure_kind: FailureKind
    result: Result
    result_sha256: Digest
    acceptance_error: RunError | None = None

    @model_validator(mode="after")
    def checksum(self):
        if digest_json(self.result.model_dump(mode="json")) != self.result_sha256:
            raise ValueError("Attempt result checksum differs")
        adapter = self.profile_configuration.adapter
        if (
            self.result.engine != adapter.engine
            or self.result.model_id != adapter.model_id
            or self.result.device.name != adapter.device
            or self.result.device.kind != ("cpu" if adapter.device == "cpu" else "cuda")
        ):
            raise ValueError("Attempt engine/model/device differs from profile")
        mismatch = (
            self.result.status != "failed"
            and self.profile_configuration.expected_model_version is not None
            and self.result.model_version != self.profile_configuration.expected_model_version
        )
        if mismatch != (self.acceptance_error is not None):
            raise ValueError("Version mismatch must have a separate acceptance error")
        if self.acceptance_error and self.acceptance_error.code != "MODEL_VERSION_MISMATCH":
            raise ValueError("Unknown acceptance error")
        expected_kind = "input_or_contract_failure" if mismatch else classify_result(self.result)
        if self.failure_kind != expected_kind:
            raise ValueError("Failure classification differs from actual result")
        return self


class RecognitionOutcome(Model):
    schema_version: Literal["0.1-experimental"] = "0.1-experimental"
    processing_id: Identifier
    request: RecognitionRequest
    source: SourceSnapshot
    created_at: datetime
    status: Literal["completed", "partial", "failed"]
    selected_attempt_id: Identifier
    attempts: list[Attempt] = Field(min_length=1, max_length=2)
    quality_status: Literal["NOT_ASSESSED"] = "NOT_ASSESSED"
    selection_basis: Literal["operator_configuration_not_quality_ranking"] = (
        "operator_configuration_not_quality_ranking"
    )

    @field_validator("created_at")
    @classmethod
    def timezone(cls, value):
        if value.utcoffset() is None:
            raise ValueError("Timezone required")
        return value

    @model_validator(mode="after")
    def coherent(self):
        if (
            self.processing_id != self.request.processing_id
            or self.source.ids != self.request.source_ids
        ):
            raise ValueError("Processing/source IDs differ from request")
        if len({a.attempt_id for a in self.attempts}) != len(self.attempts):
            raise ValueError("Duplicate attempt ID")
        selected = next(
            (a for a in self.attempts if a.attempt_id == self.selected_attempt_id), None
        )
        if selected is None or selected != self.attempts[-1]:
            raise ValueError("Selected attempt must be the last executed attempt")
        expected = (
            "failed"
            if selected.acceptance_error
            else {"success": "completed", "partial": "partial", "failed": "failed"}[
                selected.result.status
            ]
        )
        if self.status != expected:
            raise ValueError("Outcome status differs from selected result")
        if (
            self.attempts[0].profile != self.request.model
            or self.attempts[0].trigger != "manual_selection"
        ):
            raise ValueError("First attempt must match explicit model")
        if len(self.attempts) == 2 and (
            not self.request.allow_fallback
            or self.attempts[1].profile != self.request.fallback_model
            or self.attempts[0].failure_kind != "technical_failure"
            or self.attempts[1].trigger != "fallback_after_technical_failure"
        ):
            raise ValueError("Fallback is not justified by request and technical failure")
        for attempt in self.attempts:
            if (attempt.result.image_id, attempt.result.image_sha256, attempt.result.synthetic) != (
                self.source.image_id,
                self.source.image.sha256,
                self.source.synthetic,
            ):
                raise ValueError("Attempt belongs to a different source image")
            check_regions(attempt.result.regions, self.source.image.width, self.source.image.height)
        return self


class TextCorrection(Model):
    schema_version: Literal["0.1-experimental"] = "0.1-experimental"
    processing_id: Identifier
    correction_id: Identifier
    attempt_id: Identifier
    based_on_result_sha256: Digest
    corrected_text: str
    editor_id: EntityId
    corrected_at: datetime
    note: str | None = None

    @field_validator("corrected_at")
    @classmethod
    def timezone(cls, value):
        if value.utcoffset() is None:
            raise ValueError("Timezone required")
        return value
