"""Declarative runner plan using the existing validated component configurations."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from devbridge.config import Identifier, Model, relative_path
from experiments.image_preparation.prepare import Config as PreparationConfig
from experiments.ocr_adapters.adapters import EngineConfig
from experiments.ocr_evaluation.evaluate import EvaluationConfig


class Manifest(Model):
    schema_version: Literal["1.0"] = "1.0"
    samples: list[str] = Field(min_length=1)

    @field_validator("samples")
    @classmethod
    def paths(cls, values):
        checked = [relative_path(v) for v in values]
        if len(set(checked)) != len(checked):
            raise ValueError("Duplicate sample paths")
        return checked


class ModelPlan(Model):
    name: Identifier
    adapter: EngineConfig
    expected_model_version: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")


class Limits(Model):
    max_samples: Annotated[int, Field(strict=True, ge=1, le=10000)] = 100
    max_jobs: Annotated[int, Field(strict=True, ge=1, le=100000)] = 1000
    wall_budget_seconds: Annotated[float, Field(gt=0, le=86400, allow_inf_nan=False)] = 3600
    concurrency: Literal[1] = 1


class Plan(Model):
    schema_version: Literal["1.0"] = "1.0"
    dataset_root: str
    manifest: str
    weights_root: str = "experiments/ocr_adapters/weights"
    output_root: str = ".verification/ocr-benchmark"
    preparation: PreparationConfig
    models: list[ModelPlan] = Field(default_factory=list)
    evaluation: EvaluationConfig = Field(default_factory=EvaluationConfig)
    target: Literal["page", "regions"] = "page"
    limits: Limits = Field(default_factory=Limits)
    smoke_predictions: str | None = None
    input_run: str | None = None
    saved_results: list[str] = Field(default_factory=list)

    @field_validator("saved_results")
    @classmethod
    def result_paths(cls, values):
        return [relative_path(value) for value in values]

    @field_validator(
        "dataset_root", "manifest", "weights_root", "output_root", "smoke_predictions", "input_run"
    )
    @classmethod
    def paths(cls, value):
        return None if value is None else relative_path(value)

    @model_validator(mode="after")
    def coherent(self):
        if self.input_run and self.saved_results:
            raise ValueError("Select input_run or saved_results, not both")
        if len({m.name for m in self.models}) != len(self.models):
            raise ValueError("Model aliases must be unique")
        if self.target == "regions" and self.evaluation.track != "regions":
            raise ValueError("Region crop recognition requires evaluation.track=regions")
        if any(m.adapter.engine == "trocr-ru" for m in self.models) and self.target != "regions":
            raise ValueError("TrOCR requires manually registered single-line regions")
        return self
