"""Point-in-time data contract, leakage audit and chronological borrower partitions."""
from __future__ import annotations

import hashlib
import csv
import re
from datetime import datetime
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator


class DataValidationError(ValueError):
    """Dataset/configuration is unsuitable for a defensible backtest."""


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Feature(Contract):
    name: str
    kind: Literal["numeric", "categorical"]
    available_at: str


class Window(Contract):
    start: datetime
    end: datetime


class Outcome(Contract):
    column: str = "default_90dpd_12m"
    dpd_threshold: int = Field(default=90, ge=1)
    horizon_months: int = Field(default=12, ge=1, le=60)
    positive_class: Literal[1] = 1
    description: str = Field(min_length=10)

    @model_validator(mode="after")
    def default_outcome_only(self):
        if any(term in self.column.lower() for term in ("approv", "eligible", "decision")):
            raise ValueError("Historical approval decisions are not default outcomes")
        named = re.search(r"(\d+)dpd_(\d+)m", self.column.lower())
        if named and (int(named.group(1)) != self.dpd_threshold or int(named.group(2)) != self.horizon_months):
            raise ValueError("Outcome column name disagrees with the configured DPD threshold/horizon")
        return self


class Columns(Contract):
    application_id: str = "application_id"
    borrower_id: str = "borrower_id"
    application_date: str = "application_date"
    disbursement_date: str = "disbursement_date"
    observed_until: str = "performance_observed_until"
    label_available_at: str = "label_available_at"
    booked: str = "booked"
    product: str = "loan_type"
    exposure: str = "requested_amount_inr"


class LendingPolicy(Contract):
    max_bad_rate: float = Field(default=0.05, ge=0, lt=1)
    min_approved: int = Field(default=50, ge=1)
    min_approval_rate: float = Field(default=0.05, gt=0, le=1)
    lgd_assumption: float = Field(default=0.45, gt=0, le=1)
    margin_assumption: float = Field(default=0.08, ge=0, le=1)
    selection_bad_rate_buffer: float = Field(default=0.0, ge=0, lt=1)

    @model_validator(mode="after")
    def selection_buffer(self):
        if self.selection_bad_rate_buffer>self.max_bad_rate:
            raise ValueError("Selection buffer exceeds the operational bad-rate limit")
        return self


class BenchmarkRule(Contract):
    feature: str
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode="after")
    def valid_bounds(self):
        if self.minimum is None and self.maximum is None:
            raise ValueError("Benchmark rule needs a bound")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Invalid benchmark bounds")
        return self


class XGBParameters(Contract):
    n_estimators: int = Field(default=200, ge=1, le=2000)
    max_depth: int = Field(default=3, ge=1, le=12)
    learning_rate: float = Field(default=0.05, gt=0, le=1)
    min_child_weight: float = Field(default=5, ge=0)
    subsample: float = Field(default=1, gt=0, le=1)
    colsample_bytree: float = Field(default=1, gt=0, le=1)


class TrainingConfig(Contract):
    dataset_id: str = Field(min_length=1)
    source_type: Literal["real", "synthetic_fixture"]
    product: str = Field(min_length=1)
    data_as_of: datetime
    outcome: Outcome
    columns: Columns = Field(default_factory=Columns)
    features: list[Feature] = Field(min_length=1)
    windows: dict[str, Window]
    calibration: Literal["sigmoid", "isotonic"] = "sigmoid"
    candidate: Literal["xgboost", "logistic_regression"] = "xgboost"
    xgboost: XGBParameters = Field(default_factory=XGBParameters)
    lending: LendingPolicy = Field(default_factory=LendingPolicy)
    benchmark_rules: list[BenchmarkRule] = Field(default_factory=list)
    borrower_overlap: Literal["purge_later", "error"] = "purge_later"
    min_partition_rows: int = Field(default=100, ge=2)
    min_class_rows: int = Field(default=20, ge=1)
    bootstrap_samples: int = Field(default=200, ge=0, le=10000)
    audit_segments: list[str] = Field(default_factory=list)
    min_segment_rows: int = Field(default=50, ge=2)
    random_seed: int = Field(default=42, ge=0, le=2147483647)

    @model_validator(mode="after")
    def validate_contract(self):
        names = [feature.name for feature in self.features]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate feature names")
        if len(set(self.columns.model_dump().values())) != len(self.columns.model_dump()):
            raise ValueError("Data contract columns must have distinct meanings and names")
        metadata = set(self.columns.model_dump().values()) - {self.columns.exposure}
        metadata.add(self.outcome.column)
        if set(names) & (metadata | set(self.audit_segments)):
            raise ValueError("Identifiers, outcome metadata and audit segments cannot be model features")
        if self.columns.exposure not in {f.name for f in self.features if f.kind == "numeric"}:
            raise ValueError("Exposure must be an application-time numeric feature")
        if any(name in metadata or name.lower().endswith("_id") for name in self.audit_segments):
            raise ValueError("Audit segments cannot be identifiers or outcome metadata")
        for feature in self.features:
            lowered = re.sub(r"[^a-z0-9]+", "_", feature.name.lower())
            forbidden = (
                "sanction", "disburs", "time_to_", "default", "delinquen", "dpd", "past_due",
                "repayment", "recovery", "recoveries", "chargeoff", "charge_off", "writeoff",
                "write_off", "loan_status", "last_payment", "total_paid", "outstanding",
                "collection", "target", "approved", "approval", "npa", "performance",
            )
            if any(term in lowered for term in forbidden) or lowered.endswith("_id") or lowered in {"gender", "race", "religion", "caste"}:
                raise ValueError(f"Feature '{feature.name}' is outcome-related, identifying or protected")
            if feature.available_at in names or feature.available_at in metadata:
                raise ValueError("Feature availability needs a separate application-time timestamp column")
        numeric = {feature.name for feature in self.features if feature.kind == "numeric"}
        if any(rule.feature not in numeric for rule in self.benchmark_rules):
            raise ValueError("Benchmark rules must reference declared numeric features")
        if set(self.windows) != {"train", "calibration", "validation", "test"}:
            raise ValueError("Exactly four chronological windows are required")
        previous = None
        for name in ("train", "calibration", "validation", "test"):
            window = self.windows[name]
            if utc(window.start) >= utc(window.end) or (previous is not None and utc(previous) > utc(window.start)):
                raise ValueError("Windows must be nonempty, ordered and non-overlapping")
            previous = window.end
        if utc(self.data_as_of) < utc(self.windows["test"].end):
            raise ValueError("data_as_of must follow the final application window")
        return self


def utc(value):
    return pd.to_datetime(value, utc=True)


def _dates(series, name, *, allow_missing=False):
    if series.dropna().map(lambda value: isinstance(value, (int, float, bool, np.number))).any():
        raise DataValidationError(f"Timestamp column '{name}' must contain ISO dates or datetime values, not numeric values")
    values = pd.to_datetime(series, utc=True, errors="coerce", format="mixed")
    invalid = values.isna() & (series.notna() if allow_missing else True)
    if invalid.any():
        raise DataValidationError(f"Invalid or missing timestamps in '{name}': {int(invalid.sum())} rows")
    return values


def _binary(series, name, *, allow_missing=False):
    values = series.map(lambda value: {"true": 1, "false": 0, "1": 1, "0": 0}.get(str(value).lower(), value))
    numeric = pd.to_numeric(values, errors="coerce")
    invalid = (~numeric.isin([0, 1])) & (series.notna() if allow_missing else True)
    if invalid.any():
        raise DataValidationError(f"'{name}' must contain binary 0/1 values: {int(invalid.sum())} invalid rows")
    return numeric


def prepare_features(frame: pd.DataFrame, features: list[Feature]) -> pd.DataFrame:
    output = pd.DataFrame(index=frame.index)
    for feature in features:
        if feature.name not in frame:
            raise DataValidationError(f"Required feature column '{feature.name}' is missing")
        source = frame[feature.name]
        if feature.kind == "numeric":
            values = pd.to_numeric(source, errors="coerce")
            invalid = (values.isna() & source.notna()) | (values.notna() & ~np.isfinite(values))
            if invalid.any():
                raise DataValidationError(f"Invalid numeric feature '{feature.name}': {int(invalid.sum())} rows")
            output[feature.name] = values.astype(float)
        else:
            output[feature.name] = source.map(lambda value: np.nan if pd.isna(value) else str(value)).astype(object)
    return output


def load_csv(path, config: TrainingConfig) -> pd.DataFrame:
    # Preserve leading zeroes and exact borrower identifiers in CSV exports.
    with open(path, newline="", encoding="utf-8-sig") as source:
        header = next(csv.reader(source), [])
    if len(set(header)) != len(header):
        raise DataValidationError("Duplicate CSV column names")
    frame = pd.read_csv(path, dtype={config.columns.application_id: str, config.columns.borrower_id: str})
    if frame.columns.duplicated().any():
        raise DataValidationError("Duplicate CSV column names")
    return frame


def prepare_partitions(frame: pd.DataFrame, config: TrainingConfig, *, validate_test=False):
    """All windows use application dates; training labels must exist before the next stage.

    Later loans of borrowers retained in earlier partitions are purged, never moved
    backwards in time. Final-test class counts/metrics are not reported during training.
    """
    c = config.columns
    required = set(c.model_dump().values()) | {config.outcome.column}
    required |= {f.name for f in config.features} | {f.available_at for f in config.features}
    required |= set(config.audit_segments)
    if required - set(frame.columns):
        raise DataValidationError(f"Missing data columns: {sorted(required - set(frame.columns))}")
    frame = frame.copy().reset_index(drop=True)
    for name in (c.application_id, c.borrower_id):
        if frame[name].isna().any() or frame[name].astype(str).str.strip().eq("").any():
            raise DataValidationError(f"Missing identifiers in '{name}'")
        frame[name] = frame[name].astype(str).str.strip()
    if frame[c.application_id].duplicated().any():
        raise DataValidationError("Duplicate application IDs; provide one application-time snapshot per application")
    frame[c.application_date] = _dates(frame[c.application_date], c.application_date)
    booked = _binary(frame[c.booked], c.booked).eq(1)
    product = frame[c.product].eq(config.product)
    audit = {"input_rows": len(frame), "excluded_other_product": int((~product).sum()),
             "excluded_unbooked_in_product": int((product & ~booked).sum()),
             "unbooked_rows_with_ignored_labels": int((product & ~booked & frame[config.outcome.column].notna()).sum())}
    frame = frame.loc[product & booked].copy()
    if frame.empty:
        raise DataValidationError("No booked loans for the configured product")
    for name in (c.disbursement_date, c.observed_until, c.label_available_at):
        frame[name] = _dates(frame[name], name, allow_missing=True)
    if (frame[c.disbursement_date].notna() & (frame[c.disbursement_date] < frame[c.application_date])).any():
        raise DataValidationError("Disbursement precedes application date")
    # Full follow-up for positives and negatives avoids preferentially retaining early defaults.
    frame["__maturity"] = frame[c.disbursement_date].map(
        lambda value: value + pd.DateOffset(months=config.outcome.horizon_months) if pd.notna(value) else pd.NaT)
    frame["__maturity"] = pd.to_datetime(frame["__maturity"], utc=True)
    labels = _binary(frame[config.outcome.column], config.outcome.column, allow_missing=True)
    mature = (frame[c.observed_until] >= frame["__maturity"]) & (frame["__maturity"] <= utc(config.data_as_of))
    available = labels.notna() & frame[c.label_available_at].notna() & (frame[c.label_available_at] <= utc(config.data_as_of))
    premature_labels = available & mature & (frame[c.label_available_at] < frame["__maturity"])
    if premature_labels.any():
        raise DataValidationError("Full-horizon labels claim availability before the outcome window closes")
    audit["excluded_immature_or_unobserved"] = int((~mature).sum())
    audit["excluded_missing_or_unavailable_label"] = int((mature & ~available).sum())
    frame = frame.loc[mature & available].copy()
    frame[config.outcome.column] = labels.loc[frame.index].astype(int)
    features = prepare_features(frame, config.features)
    for feature in config.features:
        timestamps = _dates(frame[feature.available_at], feature.available_at, allow_missing=True)
        present = features[feature.name].notna()
        if (present & timestamps.isna()).any():
            raise DataValidationError(f"Unknown point-in-time availability for '{feature.name}'")
        if (timestamps.notna() & (timestamps > frame[c.application_date])).any():
            raise DataValidationError(f"Post-application feature snapshot for '{feature.name}'")
    exposure = features[c.exposure]
    if exposure.isna().any() or (exposure <= 0).any():
        raise DataValidationError("Exposure must be finite and positive for every eligible loan")
    # Assign windows before borrower purging; no future loan is ever moved into train.
    partitions, summaries, seen, in_window = {}, {}, set(), set()
    names = ("train", "calibration", "validation", "test")
    for index, name in enumerate(names):
        window = config.windows[name]
        part = frame.loc[(frame[c.application_date] >= utc(window.start)) & (frame[c.application_date] < utc(window.end))].copy()
        in_window.update(part.index)
        candidate_rows = len(part)
        fit_cutoff = utc(config.windows[names[index + 1]].start) if index < 3 else utc(config.data_as_of)
        label_known = part[c.label_available_at] < fit_cutoff if index < 3 else part[c.label_available_at] <= fit_cutoff
        purged_labels = int((~label_known).sum())
        part = part.loc[label_known]
        overlap = part[c.borrower_id].isin(seen)
        if overlap.any() and config.borrower_overlap == "error":
            raise DataValidationError(f"Borrower overlap into '{name}': {int(overlap.sum())} rows")
        purged_borrowers = int(overlap.sum())
        part = part.loc[~overlap].sort_values([c.application_date, c.application_id], kind="stable")
        seen.update(part[c.borrower_id])
        if name != "test" or validate_test:
            check_partition(part, config, name)
        ids = "\n".join(part[c.application_id].sort_values()).encode()
        summaries[name] = {"rows_before_stage_purge": candidate_rows, "rows": len(part),
                           "borrowers": part[c.borrower_id].nunique(),
                           "purged_unavailable_at_fit": purged_labels,
                           "purged_repeated_borrower_rows": purged_borrowers,
                           "label_cutoff": fit_cutoff.isoformat(),
                           "application_start": None if part.empty else part[c.application_date].min().isoformat(),
                           "application_end": None if part.empty else part[c.application_date].max().isoformat(),
                           "membership_sha256": hashlib.sha256(ids).hexdigest()}
        partitions[name] = part
    audit["eligible_outside_windows"] = len(frame) - len(in_window)
    audit["partitions"] = summaries
    train_x = prepare_features(partitions["train"], config.features)
    train_y = partitions["train"][config.outcome.column]
    warnings = []
    for feature in config.features:
        values = train_x[feature.name]
        if values.isna().all():
            raise DataValidationError(f"Feature '{feature.name}' has no observed training values")
        if values.nunique() == 1:
            warnings.append(f"Constant training feature: {feature.name}")
        if feature.kind == "categorical" and values.nunique() / len(values) > 0.9:
            warnings.append(f"High-cardinality categorical feature needs lineage review: {feature.name}")
        if feature.kind == "numeric" and values.notna().all() and (values.eq(train_y).all() or values.eq(1 - train_y).all()):
            raise DataValidationError(f"Training feature '{feature.name}' copies the target or its inverse")
        if feature.kind == "categorical" and 1 < values.nunique() <= 20:
            grouped = pd.DataFrame({"value": values, "target": train_y}).groupby("value")["target"].nunique()
            if len(grouped) > 1 and grouped.eq(1).all():
                raise DataValidationError(f"Categorical feature '{feature.name}' perfectly determines the training target")
    audit["warnings"] = warnings
    seen_profiles = set()
    duplicate_profiles = {}
    for name in names:
        fingerprints = pd.util.hash_pandas_object(prepare_features(partitions[name], config.features), index=False)
        duplicate_profiles[name] = int(fingerprints.isin(seen_profiles).sum())
        seen_profiles.update(fingerprints)
    audit["cross_partition_exact_feature_matches"] = duplicate_profiles
    if any(duplicate_profiles.values()):
        audit["warnings"].append("Identical feature profiles occur across partitions; inspect lineage, as legitimate profiles can also coincide.")
    audit["ignored_non_feature_columns"] = sorted(set(frame.columns) - {f.name for f in config.features} - {"__maturity"})
    audit["leakage_checks"] = ["explicit_feature_allowlist", "application_time_availability", "full_outcome_maturity",
                                "label_availability_at_each_fit", "unique_application_ids", "borrower_disjoint_partitions",
                                "training_target_copy_detection"]
    return partitions, audit


def check_partition(part, config, name):
    if len(part) < config.min_partition_rows:
        raise DataValidationError(f"'{name}' has {len(part)} rows after purging; requires {config.min_partition_rows}")
    counts = part[config.outcome.column].value_counts()
    if any(counts.get(label, 0) < config.min_class_rows for label in (0, 1)):
        raise DataValidationError(f"'{name}' needs at least {config.min_class_rows} observations in each outcome class")
