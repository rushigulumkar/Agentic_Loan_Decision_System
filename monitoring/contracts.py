"""Monitoring artifacts contain aggregates, not bank transactions or borrower IDs."""
from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from rules.policy_evidence import EvidenceResult
from serving.contracts import DefaultOutcome

NUMERIC = ("bureau_score", "monthly_income_inr", "requested_amount_inr",
           "tenure_months", "interest_rate_annual_pct", "existing_monthly_obligations_inr",
           "foir_total_obligations_pct", "essential_monthly_expenses_inr")
CATEGORICAL = ("employment_type",)
GROUPS = ("gender", "age_band", "gender_age")


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class MonitorPolicy(Frozen):
    version: str = Field(min_length=1)
    numeric_features: tuple[str, ...] = ("bureau_score", "monthly_income_inr", "requested_amount_inr", "tenure_months")
    categorical_features: tuple[str, ...] = ("employment_type",)
    group_dimensions: tuple[str, ...] = ("gender", "age_band")
    minimum_reference: int = Field(default=100, ge=10, le=100000)
    minimum_window: int = Field(default=100, ge=10, le=10000)
    minimum_group: int = Field(default=30, ge=5, le=10000)
    minimum_outcomes: int = Field(default=30, ge=5, le=10000)
    window_days: int = Field(default=30, ge=1, le=730)
    maximum_window: int = Field(default=2000, ge=10, le=10000)
    refresh_every: int = Field(default=20, ge=1, le=1000)
    maximum_report_age_hours: int = Field(default=24, ge=1, le=720)
    psi_limit: float = Field(default=0.25, gt=0)
    js_limit: float = Field(default=0.1, gt=0, le=1)
    missingness_delta_limit: float = Field(default=0.1, gt=0, le=1)
    approval_ratio_floor: float = Field(default=0.8, gt=0, lt=1)
    approval_gap_limit: float = Field(default=0.2, gt=0, le=1)
    review_gap_limit: float = Field(default=0.25, gt=0, le=1)
    good_capture_gap_limit: float = Field(default=0.2, gt=0, le=1)
    bad_rate_gap_limit: float = Field(default=0.1, gt=0, le=1)
    outcome_horizon_days: int = Field(default=365, ge=1, le=1825)
    outcome_horizon_months: int | None = Field(default=None, ge=1, le=60)
    outcome_dpd_threshold: int = Field(default=90, ge=1, le=365)
    review_out_of_range: bool = True

    @model_validator(mode="after")
    def supported(self):
        for values, allowed in ((self.numeric_features, NUMERIC), (self.categorical_features, CATEGORICAL), (self.group_dimensions, GROUPS)):
            if len(values) != len(set(values)) or set(values) - set(allowed):
                raise ValueError("Unsupported or duplicate monitoring dimension")
        if not self.numeric_features or self.maximum_window < self.minimum_window:
            raise ValueError("Monitoring requires numeric features and a sufficient window")
        if max(self.minimum_group,self.minimum_outcomes)>self.maximum_window:
            raise ValueError("Subgroup support cannot exceed the largest monitoring window")
        return self


class NumericReference(Frozen):
    name: str
    minimum: float
    maximum: float
    cuts: tuple[float, ...]
    counts: tuple[int, ...]
    missing: int = Field(ge=0)

    @model_validator(mode="after")
    def valid(self):
        if self.minimum > self.maximum or tuple(sorted(set(self.cuts))) != self.cuts:
            raise ValueError("Invalid numeric reference bounds/bins")
        if len(self.counts) != len(self.cuts)+1 or any(n < 0 for n in self.counts) or not sum(self.counts):
            raise ValueError("Invalid numeric reference counts")
        return self


class CategoryReference(Frozen):
    name: str
    categories: tuple[str, ...]
    counts: tuple[int, ...]
    missing: int = Field(ge=0)

    @model_validator(mode="after")
    def valid(self):
        if len(set(self.categories)) != len(self.categories) or len(self.categories) != len(self.counts) or any(n < 0 for n in self.counts):
            raise ValueError("Invalid categorical reference")
        if len(self.categories)>100: raise ValueError("Category cardinality exceeds the monitoring limit")
        return self


class Baseline(Frozen):
    version: str = Field(min_length=1, max_length=128)
    product: Literal["personal", "housing", "vehicle", "gold"]
    model_version: str = Field(min_length=1)
    preprocessing_version: str = Field(min_length=1)
    score_semantics: Literal["APPROVAL_PROBABILITY", "DEFAULT_PROBABILITY"]
    outcome_definition: DefaultOutcome | None = None
    source_ref: str = Field(min_length=3, max_length=512)
    data_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reference_start: datetime
    reference_end: datetime
    valid_until: datetime
    rows: int = Field(ge=10, le=1000000)
    numeric: tuple[NumericReference, ...]
    categorical: tuple[CategoryReference, ...]
    prediction_counts: tuple[int, ...] = Field(min_length=10, max_length=10)

    @model_validator(mode="after")
    def valid(self):
        if self.score_semantics=="DEFAULT_PROBABILITY" and self.outcome_definition is None:
            raise ValueError("PD references must declare their DPD threshold and calendar-month horizon")
        if any(v.tzinfo is None for v in (self.reference_start, self.reference_end, self.valid_until)):
            raise ValueError("Baseline times require timezones")
        if not self.reference_start < self.reference_end < self.valid_until:
            raise ValueError("Reference window must precede baseline expiry")
        names = [v.name for v in (*self.numeric, *self.categorical)]
        if len(set(names)) != len(names) or set(v.name for v in self.numeric)-set(NUMERIC) or set(v.name for v in self.categorical)-set(CATEGORICAL):
            raise ValueError("Invalid baseline features; protected attributes are audit-only")
        if any(sum(v.counts)+v.missing != self.rows for v in (*self.numeric, *self.categorical)):
            raise ValueError("Reference counts do not sum to the reference population")
        if any(n<0 for n in self.prediction_counts) or sum(self.prediction_counts)!=self.rows:
            raise ValueError("Prediction counts do not match the reference population")
        return self


class Finding(Frozen):
    code: str
    metric: str
    value: float | None = None
    threshold: float | None = None
    message: str
    severity: Literal["BLOCKING", "INFO"] = "BLOCKING"


class MonitorAssessment(Frozen):
    status: Literal["PASS", "REVIEW_REQUIRED"]
    score_semantics: Literal["APPROVAL_PROBABILITY", "DEFAULT_PROBABILITY"] = "APPROVAL_PROBABILITY"
    deployment_id: str | None = None
    generation: int | None = Field(default=None, ge=1)
    baseline_id: str | None = None
    baseline_sha256: str | None = None
    policy_version: str | None = None
    policy_evidence: EvidenceResult | None = None
    report_id: str | None = None
    active_alert_ids: tuple[str, ...] = ()
    findings: tuple[Finding, ...] = ()
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    coverage: Literal["WARMING_UP", "MONITORED", "UNAVAILABLE"] = "UNAVAILABLE"

    @model_validator(mode="after")
    def consistent(self):
        if self.status == "PASS" and (not self.deployment_id or not self.generation or not self.baseline_id or not self.baseline_sha256
                                      or self.active_alert_ids or any(v.severity=="BLOCKING" for v in self.findings)):
            raise ValueError("Passing monitoring requires a pinned deployment with no blocking alerts")
        if self.status == "REVIEW_REQUIRED" and not self.findings:
            raise ValueError("Monitoring review requires a recorded reason")
        return self
