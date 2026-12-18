# Reproducible training on real loan outcomes

This path trains default-risk models from your own CSV export. It does not generate
borrowers or reinterpret historical approvals as repayment outcomes. No real repayment
dataset is included; automated tests use explicitly identified synthetic fixtures.

## Run the pipeline

From the repository root:

```powershell
python -m pip install -r requirements-training.txt
python -m pipeline.train_real audit --data data/private/loans.csv --config configs/real_loan.example.json
python -m pipeline.train_real train --data data/private/loans.csv --config configs/real_loan.example.json --output artifacts/real_loan_runs/personal-v1
```

Review `development_report.json`, `development_summary.md` and the run manifest.
After locking your development choices, score the final test once:

```powershell
python -m pipeline.train_real evaluate --data data/private/loans.csv --run artifacts/real_loan_runs/personal-v1
```

Use a copy of the example configuration with your actual dates, field names, outcome
definition, feature lineage, sample-size requirements and lending constraints. The
example's 5% bad-rate limit, 45% LGD, 8% margin and benchmark cutoffs are illustrative
assumptions, not regulatory thresholds or production recommendations.

## Data contract

Supply one application-time snapshot per application, stable borrower identifiers,
and mature performance outcomes. Column names can be mapped through `columns` in
the configuration. The default schema is:

| Column | Meaning |
| --- | --- |
| `application_id` | Unique application identifier; duplicate snapshots are rejected. |
| `borrower_id` | Stable identifier across all of a borrower's loans. CSV leading zeroes are preserved. |
| `application_date` | Application timestamp, interpreted in UTC. |
| `disbursement_date` | Actual origination date, used only to define outcome maturity. |
| `booked` | Explicit 0/1 or true/false; unbooked applications are excluded. |
| `loan_type` | Product cohort; one configured product per run. |
| `performance_observed_until` | Date through which performance is known, not the export creation date. |
| `label_available_at` | First date the complete fixed-horizon label was available for modelling. |
| `default_90dpd_12m` | 1 = a 90+ DPD event within 12 calendar months of disbursement; 0 = no event with complete follow-up. |
| `feature_snapshot_at` | Availability timestamp for each declared feature in the example; per-feature timestamps can be configured instead. |
| Declared features | Explicitly allowlisted numeric/categorical values available at application time. |

The data owner must construct/validate the target from servicing records. Changing
the configured description does not calculate a different target. Do not substitute
current DPD, loan approval, charge-off status without a defined observation window,
or an outcome whose meaning differs from the configuration. A label column named
with a DPD/horizon must agree with those configured values.

Both positives and negatives require the complete outcome window. Early defaults
with incomplete follow-up are excluded along with immature negatives. This avoids
preferentially retaining defaults from recently originated cohorts. Missing/unavailable
labels are excluded, never filled with zero. Labels on unbooked applications are
counted for the audit and ignored, never used as evidence of bad borrowers.

The `source_type` and `dataset_id` document provenance supplied by the data owner;
the program cannot independently establish that an extract is real or representative.
Exports should preserve the natural cohort default rate rather than oversample cases.
Numeric monetary features and exposure are assumed to be INR.

## Four chronological windows and label latency

All window boundaries are explicit and half-open: `start <= application_date < end`.
They must be ordered and non-overlapping. There is no random row split.

| Stage | Used to fit/select | Required label availability |
| --- | --- | --- |
| Training | Median imputation, scaling, categories, logistic regression and optional XGBoost | Strictly before calibration starts |
| Calibration | A separate sigmoid-on-logit or isotonic calibrator for each model | Strictly before validation starts |
| Validation | PD cutoff and model selection | Strictly before final testing starts |
| Final test | Fixed-policy evaluation only | On/before the configured `data_as_of` |

A loan's label cannot become available before its full outcome horizon ends.
Observation and label availability must also fit the dataset's as-of date. Stage
purging removes rows whose labels arrived too late, even if their application date
belongs to that stage. A contiguous monthly split with a 12-month label horizon can
therefore lose most rows; use sufficient historical span and inspect purge counts.

Borrowers retained in an earlier partition are purged from later partitions, never
moved backwards in time. Set `borrower_overlap="error"` to refuse overlaps instead.
These later cohorts consequently evaluate borrowers unseen in earlier retained
cohorts. Repeat-borrower lending needs a separate time-safe evaluation design.

Minimum row and per-class counts are enforced on training, calibration and validation;
the final-test requirements are checked by the separate evaluation command. Training
does not calculate test performance or expose its class counts. Data-quality checks
may inspect test metadata/label validity, but never use test outcomes to fit or select.

## Leakage and input checks

The pipeline rejects duplicate application IDs, missing identifiers, invalid binary
outcomes, numeric infinities, malformed timestamps, chronology errors, unknown
availability for present features, and feature snapshots after the application.
Missing feature values can be imputed using **training-only** statistics. Entirely
missing training features are rejected. New categories are handled without fitting
on future data.

Only configured feature columns enter a model. Identifiers, outcome metadata,
post-sanction/disbursement/payment fields, approval labels and protected attributes
are blocked as features. Protected attributes may be configured as audit segments.
Declared availability timestamps must be separate from model features and outcome
metadata. Training-only checks also reject direct numeric target copies/inverses and
small categorical fields that perfectly determine the target. Constant/high-cardinality
fields and identical cross-partition feature profiles are reported for lineage review.

These checks cannot prove that a renamed feature was not backfilled or that an
availability timestamp is authentic. Keep source-system lineage and extraction logic
under version control and review fields with the data owner. No reject inference or
sampling-bias correction is performed.

## Models, calibration and policy selection

The baseline is logistic regression without class balancing. The optional candidate
is XGBoost with fixed configured parameters, seeded randomness and one worker.
No future validation/test set is passed into model fitting or early stopping.
Preprocessing is fitted once on the training period. Calibrators see only scores
and outcomes from the later calibration period, without refitting the base model.

Both sigmoid and isotonic calibration are supported. Isotonic runs with fewer than
1000 calibration observations receive an overfitting warning. Calibration is assessed
on validation and final-test data using raw-versus-calibrated metrics and reliability
tables; it is not assumed to improve every dataset. Brier score reflects more than
calibration alone. See the [scikit-learn calibration guide](https://scikit-learn.org/stable/modules/calibration.html).

An application is simulated as approved when **PD <= cutoff**. Validation searches
distinct scores with all tied scores kept together, maximizing approved count subject
to the configured observed bad-rate and minimum-volume constraints. Model selection
prefers a feasible policy, then the most validation approvals, then the lowest
calibrated validation log loss. Hyperparameters and calibration method are specified
in advance by the configuration.

If no cutoff is feasible, the run records `NO_FEASIBLE_THRESHOLD`, with a null cutoff.
Its bundle returns `REVIEW_REQUIRED`, not an invented automatic rejection or approval.
Final-test results cannot change the selected model, calibrator or threshold.

## Reports and lending metrics

Each model's report includes ROC-AUC, average precision, Gini, KS, Brier score, log
loss, expected calibration error and reliability bins. Lending simulations include:

- Approval rate, approved bad rate, good/bad capture, false approvals and false rejections.
- Approved exposure and amount-weighted bad rate.
- Expected loss: `sum(PD * assumed LGD * application-time exposure)` on approved loans.
- Observed-default loss proxy: `sum(default_flag * assumed LGD * exposure)`.
- Expected net margin proxy: `sum((1-PD) * assumed margin * exposure) - expected loss`.
- Logistic-regression, approve-all-booked and optional configured-rule comparisons.
- Borrower-cluster bootstrap 95% percentile intervals with fixed policy and seed.
- Optional final-test segment diagnostics, with small groups suppressed.

Requested principal is an EAD proxy, not a model of outstanding balance at default.
Loss/margin figures use scenario assumptions and are not realized recovery losses,
profit, discounted cash-flow valuations or causal estimates. All approval/bad-rate
denominators are eligible historically booked loans. Outcomes for previously rejected
applicants remain unknown. Segment diagnostics do not certify legal fairness.

## Reproducibility and artifacts

Each new run directory contains:

- `run_manifest.json` and checksum: dataset/configuration, source hashes, dependency
  versions, seed, split membership digests, selected model/cutoff references and artifact hashes.
- `development_report.json` / `development_summary.md`: audits, raw/calibrated
  validation metrics, policy selection and benchmarks; test scores are absent.
- One `.joblib` bundle per model containing its fitted preprocessor, classifier,
  calibrator, feature contract, outcome definition and PD policy.
- `requirements-reproduce.txt`: installed versions of the core training dependencies.
- `pipeline_source.zip`: a snapshot of the pipeline source matching the manifest hashes.
- After explicit evaluation: `final_test_report.json` and checksum, including test
  metrics, segment diagnostics and uncertainty intervals.

The deterministic run ID depends on the exact data bytes, normalized configuration,
core library versions and pipeline source hashes. Repeated training with the same
inputs/environment reproduces predictions and policy selection. Numerical identity
across operating systems, BLAS implementations or hardware is not promised. Keep the
Python version and system environment recorded with the run as well as its pinned
core dependency file.

Training refuses to overwrite an existing run. Evaluation checks dataset, source,
dependency, development-report and model checksums and recreates the same partitions.
Its exclusive `final_test.lock` prevents repeated/concurrent evaluation of that run.
If evaluation fails after acquiring the lock, `final_test_failure.json` records the
failure type. Preserve the failure and make a new run
after fixing the cause. This run-local protocol cannot prevent manual peeking or
repeated experiments in other directories; organizational holdout governance remains
necessary. No loan identifiers or row-level prediction files are exported by default.

## Serving boundary

Training stages artifacts and never activates them. `PDModelBundle` returns
calibrated **default probability**, with class 1 meaning default within its declared
DPD/calendar-month horizon. The v6 engine now serves that exact fitted bundle.
See [PD serving and activation](pd-serving.md) for packaging, lender-policy bindings,
role authorization, monitoring references and commit-time generation safeguards.

The optional `selection_bad_rate_buffer` tightens validation selection below the
operational bad-rate cap; final testing still uses the original cap. Configure it
before training, without inspecting final-test outcomes. A successful final-test
point estimate does not establish statistical assurance or real lending readiness.

The isolated demo generates 8,000 simulated default outcomes with four chronological
cohorts, training-only preprocessing and a separate sigmoid calibration cohort.
These are not historical approvals or real borrower performance. Synthetic releases
are explicitly marked and refused by live mode.

## Tests

The full test suite also requires the project's application/development dependencies
from `requirements.txt`.

```powershell
python -m pytest tests/test_real_training.py -q
python -m pytest tests/ -q
```

Tests use small labelled synthetic fixtures, with no external services or real borrower
data. They exercise chronological/borrower separation, outcome maturity and latency,
leakage failures, training-only preprocessing, both calibrators, lending arithmetic,
holdout independence, repeated-run reproducibility, artifact round-tripping and
tamper/re-evaluation rejection. Fixture metrics are not evidence of lending performance.
