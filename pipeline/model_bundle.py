"""Self-contained, application-feature-to-default-probability research artifact."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

from pipeline.real_data import Feature, prepare_features


def positive_probability(estimator, features):
    values = np.asarray(estimator.predict_proba(features), dtype=float)
    classes = list(estimator.classes_)
    if set(classes) != {0, 1} or values.shape != (len(features), 2) or not np.isfinite(values).all():
        raise ValueError("Invalid default classifier output")
    if (values < 0).any() or (values > 1).any() or not np.allclose(values.sum(axis=1), 1):
        raise ValueError("Classifier probabilities must be in [0,1] and sum to one")
    return values[:, classes.index(1)]


def logit(probability):
    clipped = np.clip(np.asarray(probability, dtype=float), 1e-8, 1 - 1e-8)
    return np.log(clipped / (1 - clipped)).reshape(-1, 1)


@dataclass
class ProbabilityCalibrator:
    method: str
    random_seed: int = 42

    def fit(self, raw_pd, y):
        if self.method == "sigmoid":
            self.estimator_ = LogisticRegression(C=1e6, solver="lbfgs", max_iter=2000,
                                                 random_state=self.random_seed)
            self.estimator_.fit(logit(raw_pd), y)
        elif self.method == "isotonic":
            self.estimator_ = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1)
            self.estimator_.fit(raw_pd, y)
        else:
            raise ValueError("Unsupported probability calibration method")
        self.fitted_rows_ = len(y)
        return self

    def predict(self, raw_pd):
        if self.method == "sigmoid":
            return self.estimator_.predict_proba(logit(raw_pd))[:, 1]
        return self.estimator_.predict(raw_pd)


@dataclass
class PDModelBundle:
    preprocessor: object
    estimator: object
    calibrator: ProbabilityCalibrator
    feature_specs: list[Feature]
    pd_threshold: float | None
    outcome_definition: dict
    model_name: str
    run_id: str
    target_semantics: str = "1=default_within_outcome_horizon; 0=nondefault"

    @property
    def classes_(self):
        return np.array([0, 1])

    def raw_default_probability(self, applications):
        features = prepare_features(applications, self.feature_specs)
        transformed = self.preprocessor.transform(features)
        return positive_probability(self.estimator, transformed)

    def predict_default_probability(self, applications):
        probability = np.asarray(self.calibrator.predict(self.raw_default_probability(applications)), dtype=float)
        if not np.isfinite(probability).all() or (probability < 0).any() or (probability > 1).any():
            raise ValueError("Invalid calibrated default probability")
        return probability

    def predict_proba(self, applications):
        pd_values = self.predict_default_probability(applications)
        return np.column_stack([1 - pd_values, pd_values])

    def policy_outcomes(self, applications):
        if self.pd_threshold is None:
            return np.full(len(applications), "REVIEW_REQUIRED", dtype=object)
        return np.where(self.predict_default_probability(applications) <= self.pd_threshold, "APPROVED", "REJECTED")
