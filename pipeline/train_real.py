"""Reproducible real-loan development and separately locked out-of-time evaluation.

Usage: python -m pipeline.train_real {audit,train,evaluate} --help
Artifacts estimate P(default). They are staged research bundles, not drop-in
replacements for the existing approval-label classifier used by the API.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from pipeline.lending_metrics import cluster_intervals, lending_metrics, probability_metrics, select_threshold
from pipeline.model_bundle import PDModelBundle, ProbabilityCalibrator, positive_probability
from pipeline.real_data import DataValidationError, TrainingConfig, load_csv, prepare_features, prepare_partitions
from pipeline.fairness import fairness_report


def canonical_json(value):
    return json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n"


def digest_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def environment():
    packages = ("numpy", "pandas", "scikit-learn", "scipy", "xgboost", "joblib", "pydantic")
    versions = {}
    for name in packages:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            if name != "xgboost":
                raise
            # Record the actual pip distribution so the environment lock can be
            # reinstalled exactly on CPU-only hosts. Both provide the xgboost module.
            versions["xgboost-cpu"] = importlib.metadata.version("xgboost-cpu")
    return {"python": platform.python_version(),
            "platform": {"system": platform.system(), "machine": platform.machine()},
            "packages": versions}


def source_hashes():
    root=Path(__file__).resolve().parents[1]
    names=("pipeline/__init__.py", "pipeline/real_data.py", "pipeline/lending_metrics.py", "pipeline/model_bundle.py",
           "pipeline/train_real.py", "pipeline/fairness.py", "monitoring/__init__.py", "monitoring/metrics.py",
           "monitoring/contracts.py", "rules/policy_evidence.py", "serving/contracts.py")
    return {name:digest_file(root/name) for name in names}


def _write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as output:
        output.write(canonical_json(value))


def read_config(path):
    return TrainingConfig.model_validate_json(Path(path).read_text(encoding="utf-8"))


def _load_data(path, config, *, validate_test=False):
    checksum = digest_file(path)
    frame = load_csv(path, config)
    if digest_file(path) != checksum:
        raise DataValidationError("Dataset changed while it was being read")
    partitions, audit = prepare_partitions(frame, config, validate_test=validate_test)
    return partitions, audit, checksum


def make_preprocessor(config):
    numeric = [feature.name for feature in config.features if feature.kind == "numeric"]
    categorical = [feature.name for feature in config.features if feature.kind == "categorical"]
    transformers = []
    if numeric:
        transformers.append(("numeric", Pipeline([
            ("impute", SimpleImputer(strategy="median", add_indicator=True)), ("scale", StandardScaler()),
        ]), numeric))
    if categorical:
        transformers.append(("categorical", Pipeline([
            ("impute", SimpleImputer(strategy="most_frequent")),
            ("encode", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
        ]), categorical))
    return ColumnTransformer(transformers, remainder="drop", n_jobs=1)


def _models(config):
    models = {"logistic_regression": LogisticRegression(C=1.0, solver="lbfgs", max_iter=2000,
                                                        random_state=config.random_seed)}
    if config.candidate == "xgboost":
        from xgboost import XGBClassifier
        models["xgboost"] = XGBClassifier(**config.xgboost.model_dump(), objective="binary:logistic",
                                         eval_metric="logloss", tree_method="hist", device="cpu", n_jobs=1,
                                         random_state=config.random_seed)
    return models


def _rule_mask(frame, config):
    mask = np.ones(len(frame), dtype=bool)
    for rule in config.benchmark_rules:
        values = np.asarray(frame[rule.feature], dtype=float)
        mask &= np.isfinite(values)
        if rule.minimum is not None:
            mask &= values >= rule.minimum
        if rule.maximum is not None:
            mask &= values <= rule.maximum
    return mask


def _benchmarks(frame, probability, config):
    labels = frame[config.outcome.column].to_numpy()
    amounts = frame[config.columns.exposure].to_numpy(dtype=float)
    kwargs = {"threshold": None, "lgd": config.lending.lgd_assumption, "margin": config.lending.margin_assumption}
    result = {"approve_all_historically_booked": lending_metrics(labels, probability, amounts,
              approved=np.ones(len(frame), dtype=bool), **kwargs)}
    if config.benchmark_rules:
        result["configured_rule_baseline"] = lending_metrics(labels, probability, amounts,
                                                            approved=_rule_mask(frame, config), **kwargs)
    return result


def train_run(data_path, config_path, output_dir):
    config = read_config(config_path)
    output_dir = Path(output_dir)
    if output_dir.exists():
        raise FileExistsError("Run directory already exists; use a new directory to preserve the original run")
    partitions, audit, checksum = _load_data(data_path, config)
    config_json = config.model_dump(mode="json")
    provenance = {"data_sha256": checksum, "config": config_json, "environment": environment(), "source_hashes": source_hashes()}
    run_id = hashlib.sha256(canonical_json(provenance).encode()).hexdigest()[:24]
    train, calibration, validation = (partitions[name] for name in ("train", "calibration", "validation"))
    preprocessor = make_preprocessor(config)
    x_train = preprocessor.fit_transform(prepare_features(train, config.features))
    x_calibration = preprocessor.transform(prepare_features(calibration, config.features))
    x_validation = preprocessor.transform(prepare_features(validation, config.features))
    if not all(np.isfinite(matrix).all() for matrix in (x_train, x_calibration, x_validation)):
        raise DataValidationError("Preprocessing produced non-finite model features")
    y_train, y_calibration, y_validation = (part[config.outcome.column].to_numpy() for part in (train, calibration, validation))
    models, reports, bundles = _models(config), {}, {}
    for name, model in models.items():
        model.fit(x_train, y_train)
        raw_calibration = positive_probability(model, x_calibration)
        raw_validation = positive_probability(model, x_validation)
        calibrator = ProbabilityCalibrator(config.calibration, config.random_seed).fit(raw_calibration, y_calibration)
        calibrated_validation = calibrator.predict(raw_validation)
        policy = select_threshold(y_validation, calibrated_validation,
                                  validation[config.columns.exposure].to_numpy(dtype=float), config.lending)
        reports[name] = {"raw_validation": probability_metrics(y_validation, raw_validation),
                         "calibrated_validation": probability_metrics(y_validation, calibrated_validation),
                         "calibration_method": config.calibration, "calibration_fit_rows": len(calibration),
                         "policy_selection": policy}
        bundles[name] = PDModelBundle(preprocessor, model, calibrator, config.features, policy["threshold"],
                                      config.outcome.model_dump(), name, run_id)
    # Lock selection using validation only. Final-test scores/labels never enter this ranking.
    def selection_key(name):
        report = reports[name]
        policy = report["policy_selection"]
        return (policy["status"] != "FEASIBLE", -policy["lending"]["approved"],
                report["calibrated_validation"]["log_loss"], name)
    selected = min(reports, key=selection_key)
    selected_policy = reports[selected]["policy_selection"]
    val_pd = bundles[selected].predict_default_probability(validation)
    development = {"run_id": run_id, "target": "probability_of_default", "positive_class": 1,
                   "audit": audit, "models": reports, "selected_model": selected,
                   "validation_benchmarks": _benchmarks(validation, val_pd, config),
                   "selection_rule": "feasible policy first, most validation approvals, then lowest calibrated log loss",
                   "final_test_evaluated": False,
                   "development_outcomes": {name: {"rows": len(partitions[name]),
                        "defaults": int(partitions[name][config.outcome.column].sum()),
                        "default_rate": float(partitions[name][config.outcome.column].mean())}
                        for name in ("train", "calibration", "validation")},
                   "limitations": ["Conditional on historical booked, fully observed loans; rejected outcomes are unknown.",
                                   "Source type and outcome meaning are supplied by the data owner, not independently verified.",
                                   "LGD and margin metrics are scenarios, not realized loss or profit.",
                                   "Later cohorts exclude borrowers retained earlier; repeat-borrower validation needs a separate design.",
                                   "Statistical leakage checks cannot establish provenance of renamed or backfilled fields."]}
    if config.calibration == "isotonic" and len(calibration) < 1000:
        development["audit"]["warnings"].append("Isotonic calibration has fewer than 1000 observations; overfitting risk is elevated.")
    output_dir.mkdir(parents=True, exist_ok=False)
    artifacts = {}
    for name, bundle in bundles.items():
        path = output_dir / f"{name}.joblib"
        joblib.dump(bundle, path)
        artifacts[name] = {"file": path.name, "sha256": digest_file(path)}
    _write_json(output_dir / "development_report.json", development)
    with zipfile.ZipFile(output_dir / "pipeline_source.zip", "x") as archive:
        for name in provenance["source_hashes"]:
            # Fixed ZIP timestamps preserve deterministic source snapshots.
            archive.writestr(zipfile.ZipInfo(name), (Path(__file__).resolve().parents[1]/name).read_bytes())
    manifest = {**provenance, "run_id": run_id, "status": "TRAINED_SELECTION_LOCKED",
                "created_at": datetime.now(timezone.utc).isoformat(), "selected_model": selected,
                "selected_pd_threshold": selected_policy["threshold"], "policy_status": selected_policy["status"],
                "target_semantics": "1=default; approve_when_pd_le_threshold",
                "deployment_status": "STAGED_NOT_ACTIVATED", "artifacts": artifacts,
                "partitions": audit["partitions"],
                "source_archive_sha256": digest_file(output_dir / "pipeline_source.zip"),
                "development_report_sha256": digest_file(output_dir / "development_report.json")}
    _write_json(output_dir / "run_manifest.json", manifest)
    (output_dir / "run_manifest.sha256").write_text(digest_file(output_dir / "run_manifest.json") + "\n", encoding="utf-8")
    (output_dir / "requirements-reproduce.txt").write_text(
        "\n".join(f"{name}=={version}" for name, version in manifest["environment"]["packages"].items()) + "\n", encoding="utf-8")
    _write_summary(output_dir / "development_summary.md", development)
    return manifest


def _write_summary(path, report):
    lines = ["# Loan default model validation", "", f"Run: `{report['run_id']}`",
             f"Selected model (validation only): `{report['selected_model']}`", "",
             "| Model | Validation AUC | Brier | Approval rate | Approved bad rate | Policy |",
             "| --- | --- | --- | --- | --- | --- |"]
    for name, model in report["models"].items():
        quality, policy = model["calibrated_validation"], model["policy_selection"]
        lending = policy["lending"]
        lines.append(f"| {name} | {quality['roc_auc']:.4f} | {quality['brier_score']:.4f} | "
                     f"{lending['approval_rate']:.2%} | {lending['approved_bad_rate']} | {policy['status']} |")
    lines += ["", "Final test has not been scored. Run the separate evaluate command after reviewing the locked development result.",
              "", "Results apply to historical booked loans. Expected loss uses configured LGD assumptions."]
    with Path(path).open("x", encoding="utf-8") as output:
        output.write("\n".join(lines) + "\n")


def evaluate_run(data_path, run_dir):
    run_dir = Path(run_dir)
    if (run_dir / "final_test.lock").exists():
        raise FileExistsError("Final test has already been requested for this run; inspect its existing report or failure")
    manifest_path = run_dir / "run_manifest.json"
    if digest_file(manifest_path) != (run_dir / "run_manifest.sha256").read_text(encoding="utf-8").strip():
        raise DataValidationError("Run manifest checksum mismatch")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["status"] != "TRAINED_SELECTION_LOCKED" or manifest["environment"] != environment() or manifest["source_hashes"] != source_hashes():
        raise DataValidationError("Run status, code or dependency versions differ from the locked training run")
    if digest_file(run_dir / "pipeline_source.zip") != manifest["source_archive_sha256"]:
        raise DataValidationError("Pipeline source archive checksum mismatch")
    if digest_file(run_dir / "development_report.json") != manifest["development_report_sha256"]:
        raise DataValidationError("Development report checksum mismatch")
    if digest_file(data_path) != manifest["data_sha256"]:
        raise DataValidationError("Evaluation requires the exact dataset snapshot used to define the run")
    config = TrainingConfig.model_validate(manifest["config"])
    partitions, audit, checksum = _load_data(data_path, config, validate_test=True)
    test = partitions["test"]
    development = json.loads((run_dir / "development_report.json").read_text(encoding="utf-8"))
    if audit["partitions"] != development["audit"]["partitions"]:
        raise DataValidationError("Partition membership differs from the locked run")
    bundles = {}
    for name, artifact in manifest["artifacts"].items():
        if Path(artifact["file"]).name != artifact["file"]:
            raise DataValidationError("Artifact filename must be relative to the run directory")
        path = run_dir / artifact["file"]
        if digest_file(path) != artifact["sha256"]:
            raise DataValidationError("Model bundle checksum mismatch")
        bundle = joblib.load(path)
        if not isinstance(bundle, PDModelBundle) or bundle.run_id != manifest["run_id"]:
            raise DataValidationError("Model bundle belongs to another run")
        bundles[name] = bundle
    # Exclusive lock prevents concurrent/repeated peeking through this command.
    lock = run_dir / "final_test.lock"
    with lock.open("x", encoding="utf-8") as marker:
        marker.write("Final-test evaluation requested; this run cannot be evaluated again.\n")
    try:
        models = {}
        labels = test[config.outcome.column].to_numpy()
        exposure = test[config.columns.exposure].to_numpy(dtype=float)
        for name, bundle in bundles.items():
            raw_pd = bundle.raw_default_probability(test)
            calibrated = bundle.calibrator.predict(raw_pd)
            models[name] = {"raw_test": probability_metrics(labels, raw_pd),
                            "calibrated_test": probability_metrics(labels, calibrated),
                            "lending": lending_metrics(labels, calibrated, exposure, threshold=bundle.pd_threshold,
                                lgd=config.lending.lgd_assumption, margin=config.lending.margin_assumption)}
        selected = manifest["selected_model"]
        selected_bundle = bundles[selected]
        pd_values = selected_bundle.predict_default_probability(test)
        selected_lending = models[selected]["lending"]
        intervals = cluster_intervals(labels, pd_values, exposure, test[config.columns.borrower_id],
            threshold=selected_bundle.pd_threshold, lgd=config.lending.lgd_assumption,
            margin=config.lending.margin_assumption, samples=config.bootstrap_samples, seed=config.random_seed)
        segments = {}
        for column in config.audit_segments:
            groups, suppressed = {}, 0
            for value, positions in test.groupby(column, dropna=False).indices.items():
                if len(positions) < config.min_segment_rows:
                    suppressed += 1
                    continue
                groups[str(value)] = {"quality": probability_metrics(labels[positions], pd_values[positions]),
                    "lending": lending_metrics(labels[positions], pd_values[positions], exposure[positions],
                        threshold=selected_bundle.pd_threshold, lgd=config.lending.lgd_assumption, margin=config.lending.margin_assumption)}
            segments[column] = {"groups": groups, "suppressed_small_groups": suppressed}
        report = {"run_id": manifest["run_id"], "evaluated_at": datetime.now(timezone.utc).isoformat(),
                  "status": "FINAL_TEST_EVALUATED",
                  "selected_model": selected, "selection_locked_before_test": True,
                  "data_sha256": checksum, "models": models, "selected_model_intervals": intervals,
                  "test_partition": audit["partitions"]["test"], "segments": segments,
                  "subgroup_lending":fairness_report(test,pd_values,threshold=selected_bundle.pd_threshold,
                      segments=config.audit_segments,minimum_group=config.min_segment_rows,
                      exposure_column=config.columns.exposure,outcome_column=config.outcome.column),
                  "benchmarks": _benchmarks(test, pd_values, config),
                  "policy_status_from_validation": manifest["policy_status"],
                  "test_policy_meets_point_estimate_constraints": bool(
                      manifest["policy_status"] == "FEASIBLE" and selected_lending["approved"] >= config.lending.min_approved
                      and selected_lending["approval_rate"] >= config.lending.min_approval_rate
                      and selected_lending["approved_bad_rate"] <= config.lending.max_bad_rate),
                  "deployment_status": "STAGED_NOT_ACTIVATED",
                  "limitations": development["limitations"]}
        _write_json(run_dir / "final_test_report.json", report)
        (run_dir / "final_test_report.sha256").write_text(digest_file(run_dir / "final_test_report.json") + "\n", encoding="utf-8")
        return report

    except Exception as error:
        _write_json(run_dir / "final_test_failure.json", {
            "run_id": manifest["run_id"], "status": "FINAL_TEST_FAILED_AFTER_LOCK",
            "error_type": type(error).__name__,
            "message": "Preserve this run and inspect the local exception; the final-test lock remains in place.",
        })
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("audit", "train"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True, type=Path)
        command.add_argument("--config", required=True, type=Path)
        if name == "train":
            command.add_argument("--output", required=True, type=Path)
    evaluate = commands.add_parser("evaluate")
    evaluate.add_argument("--data", required=True, type=Path)
    evaluate.add_argument("--run", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "audit":
            config = read_config(args.config)
            _, audit, checksum = _load_data(args.data, config)
            print(canonical_json({"data_sha256": checksum, "audit": audit}), end="")
        elif args.command == "train":
            result = train_run(args.data, args.config, args.output)
            print(canonical_json({"run_id": result["run_id"], "selected_model": result["selected_model"],
                                  "policy_status": result["policy_status"], "output": str(args.output)}), end="")
        else:
            result = evaluate_run(args.data, args.run)
            print(canonical_json({"run_id": result["run_id"], "selected_model": result["selected_model"],
                                  "report": str(args.run / "final_test_report.json")}), end="")
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(2, f"Validation stopped: {exc}\n")


if __name__ == "__main__":
    main()
