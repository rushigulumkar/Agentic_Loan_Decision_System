from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class DefaultOutcome(Frozen):
    column: str
    dpd_threshold: int = Field(ge=1)
    horizon_months: int = Field(ge=1, le=60)
    positive_class: Literal[1] = 1
    description: str = Field(min_length=10)


class PDRelease(Frozen):
    format_version: Literal[1] = 1
    release_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,128}$")
    run_id: str
    product: str
    data_mode: Literal["LIVE", "SYNTHETIC_DEMO"]
    score_semantics: Literal["DEFAULT_PROBABILITY"] = "DEFAULT_PROBABILITY"
    model_name: str
    artifact_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    preprocessing_version: str
    pd_threshold: float = Field(ge=0, le=1)
    outcome_definition: DefaultOutcome
    calibration_method: Literal["sigmoid", "isotonic"]
    calibration_rows: int = Field(gt=0)
    feature_specs: tuple[dict, ...]
    source_data_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    run_manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    final_report_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewed_by: str = Field(min_length=1)
    evidence_ref: str = Field(min_length=1)
    justification: str = Field(min_length=10)
    created_at: datetime
    valid_until: datetime

    @model_validator(mode="after")
    def dates(self):
        if self.created_at.tzinfo is None or self.valid_until.tzinfo is None or self.created_at>=self.valid_until:
            raise ValueError("A release requires an aware, nonempty validity interval")
        return self


class ModelReference(Frozen):
    deployment_id: str
    generation: int = Field(ge=1)
    release_id: str
    release_sha256: str
    run_id: str
    product: str
    data_mode: Literal["LIVE", "SYNTHETIC_DEMO"]
    model_name: str
    model_version: str
    preprocessing_version: str
    pd_threshold: float = Field(ge=0, le=1)
    outcome_definition: DefaultOutcome
    calibration_method: Literal["sigmoid", "isotonic"]
    calibration_rows: int = Field(gt=0)
    valid_until: datetime

    @model_validator(mode="after")
    def timezone(self):
        if self.valid_until.tzinfo is None:raise ValueError("Model expiry requires a timezone")
        return self
