"""Fixture-only tests: these observations are NOT real lending performance evidence."""
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from pipeline.lending_metrics import cluster_intervals, lending_metrics, probability_metrics, select_threshold
from pipeline.model_bundle import ProbabilityCalibrator
from pipeline.real_data import DataValidationError, LendingPolicy, TrainingConfig, load_csv, prepare_partitions
from pipeline.train_real import digest_file, evaluate_run, main, train_run


@pytest.fixture
def loan_data():
    rng = np.random.RandomState(123)
    dates = ["2017-01-01", "2018-06-01", "2019-09-01", "2020-12-01"]
    rows = []
    for stage, date in enumerate(dates):
        for index in range(40):
            application = pd.Timestamp(date, tz="UTC") + pd.Timedelta(days=index)
            disbursement = application + pd.Timedelta(days=2)
            availability = disbursement + pd.DateOffset(months=12) + pd.Timedelta(days=2)
            bad = int(index % 4 == 0)
            rows.append({"application_id": f"{stage}-{index:04d}", "borrower_id": f"B-{stage}-{index:04d}",
                "application_date": application.isoformat(), "disbursement_date": disbursement.isoformat(),
                "feature_snapshot_at": (application - pd.Timedelta(hours=1)).isoformat(),
                "performance_observed_until": availability.isoformat(), "label_available_at": availability.isoformat(),
                "booked": True, "loan_type": "personal", "default_90dpd_12m": bad,
                "bureau_score": 730 - bad * 75 + float(rng.normal(0, 55)),
                "monthly_income_inr": 50000 + float(rng.uniform(0, 30000)),
                "requested_amount_inr": 200000 + index * 2500,
                "employment_type": ["salaried", "contract", "self_employed"][index % 3],
                "gender": "Female" if index % 2 else "Male"})
    return pd.DataFrame(rows)


@pytest.fixture
def training_config():
    return TrainingConfig.model_validate({
        "dataset_id": "synthetic-unit-test-only", "source_type": "synthetic_fixture", "product": "personal",
        "data_as_of": "2022-05-01T00:00:00Z",
        "outcome": {"description": "Fixture: 90+ DPD within 12 calendar months; 1 denotes default."},
        "features": [
            {"name": name, "kind": kind, "available_at": "feature_snapshot_at"}
            for name, kind in [("bureau_score", "numeric"), ("monthly_income_inr", "numeric"),
                               ("requested_amount_inr", "numeric"), ("employment_type", "categorical")]],
        "windows": {
            "train": {"start": "2017-01-01T00:00:00Z", "end": "2017-04-01T00:00:00Z"},
            "calibration": {"start": "2018-06-01T00:00:00Z", "end": "2018-09-01T00:00:00Z"},
            "validation": {"start": "2019-09-01T00:00:00Z", "end": "2019-12-01T00:00:00Z"},
            "test": {"start": "2020-12-01T00:00:00Z", "end": "2021-03-01T00:00:00Z"}},
        "candidate": "xgboost", "xgboost": {"n_estimators": 20, "max_depth": 2, "min_child_weight": 1},
        "lending": {"max_bad_rate": 0.4, "min_approved": 4, "min_approval_rate": 0.1},
        "benchmark_rules": [{"feature": "bureau_score", "minimum": 720}],
        "min_partition_rows": 8, "min_class_rows": 2, "bootstrap_samples": 12,
        "audit_segments": ["gender"], "min_segment_rows": 8})


def write_inputs(tmp_path, frame, config, stem="loans"):
    data_path, config_path = tmp_path / f"{stem}.csv", tmp_path / f"{stem}.json"
    frame.to_csv(data_path, index=False)
    config_path.write_text(config.model_dump_json(indent=2), encoding="utf-8")
    return data_path, config_path


def test_chronological_splits_are_borrower_disjoint(loan_data, training_config):
    loan_data.loc[40, "borrower_id"] = loan_data.loc[0, "borrower_id"]
    parts, audit = prepare_partitions(loan_data, training_config, validate_test=True)
    assert [len(parts[name]) for name in ("train", "calibration", "validation", "test")] == [40, 39, 40, 40]
    seen = set()
    previous_max = None
    for name in ("train", "calibration", "validation", "test"):
        part = parts[name]
        borrowers = set(part.borrower_id)
        assert not seen & borrowers
        seen |= borrowers
        if previous_max is not None:
            assert previous_max < part.application_date.min()
        previous_max = part.application_date.max()
    assert audit["partitions"]["calibration"]["purged_repeated_borrower_rows"] == 1


def test_labels_not_yet_available_at_fit_are_purged(loan_data, training_config):
    loan_data.loc[0, "label_available_at"] = "2018-06-01T00:00:00Z"
    parts, audit = prepare_partitions(loan_data, training_config)
    assert len(parts["train"]) == 39
    assert audit["partitions"]["train"]["purged_unavailable_at_fit"] == 1


def test_rejected_and_immature_loans_are_not_labeled_bad(loan_data, training_config):
    loan_data.loc[0, "booked"] = False
    loan_data.loc[0, "default_90dpd_12m"] = 1
    loan_data.loc[1, "performance_observed_until"] = "2017-06-01T00:00:00Z"
    parts, audit = prepare_partitions(loan_data, training_config)
    assert len(parts["train"]) == 38
    assert audit["excluded_unbooked_in_product"] == 1
    assert audit["unbooked_rows_with_ignored_labels"] == 1
    assert audit["excluded_immature_or_unobserved"] == 1


@pytest.mark.parametrize("feature", ["sanctioned_amount_inr", "time_to_sanction_days", "last_payment_amount", "borrower_id", "default_90dpd_12m", "gender"])
def test_outcome_identifier_and_protected_features_are_blocked(training_config, feature):
    config = training_config.model_dump(mode="json")
    config["features"].append({"name": feature, "kind": "numeric", "available_at": "feature_snapshot_at"})
    with pytest.raises(ValidationError):
        TrainingConfig.model_validate(config)


@pytest.mark.parametrize("change,message", [
    ((0, "feature_snapshot_at", "2017-01-02T00:00:00Z"), "Post-application"),
    ((0, "feature_snapshot_at", None), "Unknown point-in-time"),
    ((0, "label_available_at", "2017-06-01T00:00:00Z"), "before the outcome window"),
    ((0, "default_90dpd_12m", 2), "binary"),
    ((0, "bureau_score", float("inf")), "Invalid numeric"),
    ((0, "requested_amount_inr", 0), "Exposure"),
    ((0, "disbursement_date", "2016-01-01T00:00:00Z"), "precedes application"),
])
def test_invalid_lineage_or_values_fail_fast(loan_data, training_config, change, message):
    row, column, value = change
    loan_data.loc[row, column] = value
    with pytest.raises(DataValidationError, match=message):
        prepare_partitions(loan_data, training_config)


def test_duplicate_applications_and_overlapping_windows_fail(loan_data, training_config):
    duplicated = pd.concat([loan_data, loan_data.iloc[[0]]], ignore_index=True)
    with pytest.raises(DataValidationError, match="Duplicate application"):
        prepare_partitions(duplicated, training_config)
    config = training_config.model_dump(mode="json")
    config["windows"]["calibration"]["start"] = config["windows"]["train"]["start"]
    with pytest.raises(ValidationError, match="ordered and non-overlapping"):
        TrainingConfig.model_validate(config)


def test_renamed_target_copy_is_detected_on_training_only(loan_data, training_config):
    loan_data["bureau_score"] = loan_data.default_90dpd_12m
    with pytest.raises(DataValidationError, match="copies the target"):
        prepare_partitions(loan_data, training_config)


def test_borrower_overlap_error_mode(loan_data, training_config):
    loan_data.loc[40, "borrower_id"] = loan_data.loc[0, "borrower_id"]
    config = training_config.model_copy(update={"borrower_overlap": "error"})
    with pytest.raises(DataValidationError, match="Borrower overlap"):
        prepare_partitions(loan_data, config)


def test_csv_duplicate_header_and_leading_zero_ids(tmp_path, loan_data, training_config):
    path = tmp_path / "duplicate.csv"
    path.write_text("application_id,application_id\n1,2\n", encoding="utf-8")
    with pytest.raises(DataValidationError, match="Duplicate CSV"):
        load_csv(path, training_config)
    loan_data["borrower_id"] = [str(index).zfill(8) for index in range(len(loan_data))]
    loan_data.to_csv(path, index=False)
    assert load_csv(path, training_config).borrower_id.iloc[0] == "00000000"


def test_lending_economics_and_denominators_are_correct():
    report = lending_metrics([0, 1, 0, 1], [0.1, 0.2, 0.7, 0.9], [100, 200, 300, 400], threshold=0.2, lgd=0.5, margin=0.1)
    assert report["approved"] == 2
    assert report["approval_rate"] == report["approved_bad_rate"] == 0.5
    assert report["false_approvals_defaulted"] == report["false_rejections_nondefaulted"] == 1
    assert report["expected_loss_inr"] == pytest.approx(25)
    assert report["expected_loss_rate"] == pytest.approx(25 / 300)
    assert report["observed_default_loss_proxy_inr"] == 100
    assert report["expected_net_margin_proxy_inr"] == pytest.approx(0)
    empty = lending_metrics([0, 1], [0.1, 0.9], [100, 100], threshold=None, lgd=0.5, margin=0)
    assert empty["approved"] == 0 and empty["approved_bad_rate"] is None
    assert empty["expected_loss_rate"] is None
    assert empty["false_rejections_nondefaulted"] is None
    assert empty["policy_action"] == "MANUAL_REVIEW_REQUIRED"


def test_threshold_keeps_ties_and_reports_infeasible_policy():
    policy = LendingPolicy(max_bad_rate=0.25, min_approved=2, min_approval_rate=0.1)
    selected = select_threshold([0, 1, 0, 1], [0.1, 0.1, 0.3, 0.9], [100] * 4, policy)
    assert selected["status"] == "NO_FEASIBLE_THRESHOLD"
    assert selected["threshold"] is None
    policy = LendingPolicy(max_bad_rate=0.5, min_approved=2, min_approval_rate=0.1)
    selected = select_threshold([0, 1, 0, 1], [0.1, 0.1, 0.3, 0.9], [100] * 4, policy)
    assert selected["threshold"] == 0.9
    assert selected["lending"]["approved"] == 4


def test_probability_quality_and_reliability_boundaries():
    quality = probability_metrics([0, 1], [0, 1])
    assert quality["roc_auc"] == quality["gini"] == quality["ks"] == 1
    assert quality["brier_score"] == quality["ece_uniform_10_bins"] == 0
    assert sum(bin["rows"] for bin in quality["reliability"]) == 2
    assert probability_metrics([0, 0], [0.1, 0.2])["roc_auc"] is None
    with pytest.raises(ValueError):
        probability_metrics([0, 1], [0.1, float("nan")])


@pytest.mark.parametrize("method", ["sigmoid", "isotonic"])
def test_calibrators_fit_once_on_separate_scores(method):
    calibrator = ProbabilityCalibrator(method).fit(np.linspace(0.05, 0.95, 20), np.array([0] * 10 + [1] * 10))
    predicted = calibrator.predict(np.array([0, 0.25, 0.75, 1]))
    assert calibrator.fitted_rows_ == 20
    assert np.isfinite(predicted).all() and ((0 <= predicted) & (predicted <= 1)).all()
    assert predicted[0] <= predicted[-1]


def test_cluster_bootstrap_is_reproducible_and_keeps_borrowers_together():
    kwargs = dict(threshold=0.5, lgd=0.45, margin=0.08, samples=20, seed=7)
    a = cluster_intervals([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9], [100] * 4, ["A", "A", "B", "B"], **kwargs)
    b = cluster_intervals([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9], [100] * 4, ["A", "A", "B", "B"], **kwargs)
    assert a == b and a["borrowers"] == 2
    assert a["intervals"]["roc_auc"]["valid_samples"] < 20


def test_training_then_locked_out_of_time_evaluation(tmp_path, loan_data, training_config):
    data, config = write_inputs(tmp_path, loan_data, training_config)
    output = tmp_path / "run"
    manifest = train_run(data, config, output)
    assert manifest["deployment_status"] == "STAGED_NOT_ACTIVATED"
    assert manifest["target_semantics"] == "1=default; approve_when_pd_le_threshold"
    assert not (output / "final_test_report.json").exists()
    assert set(manifest["artifacts"]) == {"logistic_regression", "xgboost"}
    development = json.loads((output / "development_report.json").read_text())
    assert development["final_test_evaluated"] is False
    assert development["audit"]["partitions"]["test"].get("defaults") is None
    report = evaluate_run(data, output)
    assert report["selection_locked_before_test"] is True
    assert report["selected_model"] == manifest["selected_model"]
    assert report["models"][manifest["selected_model"]]["calibrated_test"]["rows"] == 40
    assert report["selected_model_intervals"]["requested_samples"] == 12
    assert set(report["segments"]["gender"]["groups"]) == {"Female", "Male"}
    assert report["subgroup_lending"]["threshold_locked_before_test"] is True
    assert report["subgroup_lending"]["groups"]["gender"]["status"] == "MEASURED"
    with pytest.raises(FileExistsError):
        evaluate_run(data, output)
    with pytest.raises(FileExistsError):
        train_run(data, config, output)


def test_test_labels_do_not_influence_models_calibration_or_thresholds(tmp_path, loan_data, training_config):
    config = training_config.model_copy(update={"candidate": "logistic_regression"})
    paths = write_inputs(tmp_path, loan_data, config, "original")
    first = train_run(*paths, tmp_path / "first")
    changed = loan_data.copy()
    changed.loc[120:, "default_90dpd_12m"] = 1 - changed.loc[120:, "default_90dpd_12m"]
    other_paths = write_inputs(tmp_path, changed, config, "changed")
    second = train_run(*other_paths, tmp_path / "second")
    a = joblib.load(tmp_path / "first" / first["artifacts"]["logistic_regression"]["file"])
    b = joblib.load(tmp_path / "second" / second["artifacts"]["logistic_regression"]["file"])
    assert np.array_equal(a.predict_default_probability(loan_data.iloc[120:]), b.predict_default_probability(loan_data.iloc[120:]))
    assert a.pd_threshold == b.pd_threshold
    assert np.array_equal(a.calibrator.estimator_.coef_, b.calibrator.estimator_.coef_)


def test_preprocessing_is_fit_on_train_and_bundle_roundtrips(tmp_path, loan_data, training_config):
    loan_data.loc[120:, "monthly_income_inr"] = 1e9
    loan_data.loc[0, "monthly_income_inr"] = np.nan
    config = training_config.model_copy(update={"candidate": "logistic_regression"})
    data, conf = write_inputs(tmp_path, loan_data, config)
    manifest = train_run(data, conf, tmp_path / "run")
    bundle = joblib.load(tmp_path / "run/logistic_regression.joblib")
    median = loan_data.iloc[:40].monthly_income_inr.median()
    imputer = bundle.preprocessor.named_transformers_["numeric"].named_steps["impute"]
    assert imputer.statistics_[1] == pytest.approx(median)
    assert bundle.calibrator.fitted_rows_ == 40
    assert bundle.predict_proba(loan_data.iloc[:2]).shape == (2, 2)
    assert manifest["artifacts"]["logistic_regression"]["sha256"] == digest_file(tmp_path / "run/logistic_regression.joblib")


def test_same_inputs_produce_same_predictions_run_id_and_policy(tmp_path, loan_data, training_config):
    config = training_config.model_copy(update={"candidate": "logistic_regression"})
    paths = write_inputs(tmp_path, loan_data, config)
    a = train_run(*paths, tmp_path / "a")
    b = train_run(*paths, tmp_path / "b")
    assert a["run_id"] == b["run_id"]
    assert a["selected_pd_threshold"] == b["selected_pd_threshold"]
    first = joblib.load(tmp_path / "a/logistic_regression.joblib")
    second = joblib.load(tmp_path / "b/logistic_regression.joblib")
    assert np.array_equal(first.predict_default_probability(loan_data), second.predict_default_probability(loan_data))


def test_evaluation_rejects_changed_data_or_artifacts(tmp_path, loan_data, training_config):
    config = training_config.model_copy(update={"candidate": "logistic_regression"})
    data, conf = write_inputs(tmp_path, loan_data, config)
    run = tmp_path / "run"
    train_run(data, conf, run)
    with data.open("a") as output:
        output.write("\n")
    with pytest.raises(DataValidationError, match="exact dataset snapshot"):
        evaluate_run(data, run)
    loan_data.to_csv(data, index=False)
    with (run / "logistic_regression.joblib").open("ab") as output:
        output.write(b"tamper")
    with pytest.raises(DataValidationError, match="checksum"):
        evaluate_run(data, run)


def test_cli_audit_and_validation_failure_exit_codes(tmp_path, loan_data, training_config, capsys):
    data, conf = write_inputs(tmp_path, loan_data, training_config)
    main(["audit", "--data", str(data), "--config", str(conf)])
    result = json.loads(capsys.readouterr().out)
    assert result["audit"]["input_rows"] == 160
    with pytest.raises(SystemExit) as exc:
        main(["audit", "--data", str(tmp_path / "missing.csv"), "--config", str(conf)])
    assert exc.value.code == 2


def test_infeasible_policy_is_staged_for_review_not_automatic_rejection(tmp_path, loan_data, training_config):
    settings = training_config.model_dump(mode="json")
    settings["candidate"] = "logistic_regression"
    settings["lending"]["min_approved"] = 1000
    config = TrainingConfig.model_validate(settings)
    data, conf = write_inputs(tmp_path, loan_data, config)
    run = tmp_path / "run"
    manifest = train_run(data, conf, run)
    bundle = joblib.load(run / "logistic_regression.joblib")
    assert manifest["policy_status"] == "NO_FEASIBLE_THRESHOLD"
    assert manifest["selected_pd_threshold"] is None
    assert set(bundle.policy_outcomes(loan_data)) == {"REVIEW_REQUIRED"}
    report = evaluate_run(data, run)
    assert report["test_policy_meets_point_estimate_constraints"] is False
    assert report["models"]["logistic_regression"]["lending"]["false_rejections_nondefaulted"] is None


def test_validation_labels_never_fit_the_classifier_or_calibrator(tmp_path, loan_data, training_config):
    config = training_config.model_copy(update={"candidate": "logistic_regression"})
    paths = write_inputs(tmp_path, loan_data, config, "first")
    train_run(*paths, tmp_path / "first-run")
    changed = loan_data.copy()
    changed.loc[80:119, "default_90dpd_12m"] = 1 - changed.loc[80:119, "default_90dpd_12m"]
    paths = write_inputs(tmp_path, changed, config, "second")
    train_run(*paths, tmp_path / "second-run")
    first = joblib.load(tmp_path / "first-run/logistic_regression.joblib")
    second = joblib.load(tmp_path / "second-run/logistic_regression.joblib")
    assert np.array_equal(first.estimator.coef_, second.estimator.coef_)
    assert np.array_equal(first.calibrator.estimator_.coef_, second.calibrator.estimator_.coef_)


def test_evaluation_failure_preserves_lock_and_failure_record(tmp_path, loan_data, training_config, monkeypatch):
    from pipeline import train_real
    config = training_config.model_copy(update={"candidate": "logistic_regression"})
    data, conf = write_inputs(tmp_path, loan_data, config)
    run = tmp_path / "run"
    train_run(data, conf, run)
    def fail(*args, **kwargs):
        raise RuntimeError("metric computation failed")
    monkeypatch.setattr(train_real, "cluster_intervals", fail)
    with pytest.raises(RuntimeError):
        evaluate_run(data, run)
    assert (run / "final_test.lock").exists()
    assert not (run / "final_test_report.json").exists()
    failure = json.loads((run / "final_test_failure.json").read_text())
    assert failure["status"] == "FINAL_TEST_FAILED_AFTER_LOCK"


def test_isotonic_bundle_roundtrips_and_flags_small_calibration_sample(tmp_path, loan_data, training_config):
    config = training_config.model_copy(update={"candidate": "logistic_regression", "calibration": "isotonic"})
    data, conf = write_inputs(tmp_path, loan_data, config)
    run = tmp_path / "run"
    train_run(data, conf, run)
    development = json.loads((run / "development_report.json").read_text())
    assert any("Isotonic" in warning for warning in development["audit"]["warnings"])
    report = evaluate_run(data, run)
    assert report["models"]["logistic_regression"]["calibrated_test"]["rows"] == 40
