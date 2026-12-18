# Authoritative decision engine

The v6 engine creates one immutable `DecisionRecord`. The API outcome, borrower
notice, technical explanation, and audit JSON are projections of that record.
An LLM cannot set eligibility, invent a probability, or replace the recorded reason.

## Outcomes

| Outcome | Condition |
| --- | --- |
| `APPROVED` | Every required check passed and calibrated default probability is at or below the reviewed PD limit. |
| `REJECTED` | Every required check passed and calibrated default probability exceeds the reviewed PD limit. |
| `REVIEW_REQUIRED` | Evidence is missing or inconsistent, a policy check fails or raises a warning, a soft concern is identified, a required dependency fails, or the product is unsupported. |

Hard policy failures now require review rather than automatically rejecting the
borrower. A review response has `loan_eligible=false`; this does **not** mean a
rejection. Unavailable probabilities, risk scores and risk grades are `null`, with
an empty `prediction_probability` map when no model score exists.

The legacy `confidence_score` is `0.0` until a measured confidence estimator is
implemented. It is not a calibrated confidence or probability of repayment.

## Required checks and evidence

Required checks are input evidence, hard policy, policy retrieval, soft compliance,
consented cash-flow verification and affordability stress tests, supplementary risk
assessment, calibrated model deployment, preprocessing, model prediction, and model monitoring. Failures stop
later processing and are recorded as `MISSING`, `FAILED` or `ERROR` with reason
codes. Required checks that were never reached are absent; absence cannot support
an automatic decision.

Explicit evidence includes bureau score, income, requested amount, tenure,
interest rate, existing monthly obligations (including an explicit zero), age,
PEP-screening result, KFS issuance, and KYC confirmation, document type and mode.
Secured products also require a positive collateral valuation.

`ovd_provided=true`, `kfs_provided=true`, and `pep_flag=false` are assertions by
the calling system. This change does not connect to a KYC, bureau, or screening
provider and does not independently verify those assertions.

Example request:

```json
{
  "loan_type": "personal",
  "age_years": 35,
  "bureau_score": 780,
  "monthly_income_inr": 100000,
  "existing_monthly_obligations_inr": 10000,
  "essential_monthly_expenses_inr": 30000,
  "borrower_subject_id": "opaque-provider-borrower-id",
  "cashflow_evidence_id": "imported-statement-evidence-id",
  "requested_amount_inr": 300000,
  "tenure_months": 36,
  "interest_rate_annual_pct": 12,
  "pep_flag": false,
  "kfs_provided": true,
  "ovd_provided": true,
  "ovd_type": "PAN",
  "kyc_mode": "Offline"
}
```

EMI, FOIR and secured-product LTV are calculated from requested terms. Zero-rate
loans use principal / tenure. Optional supplied ratios must agree within 1% or
INR 1 for EMI (whichever is larger), 0.1 percentage point for FOIR, and 0.005 for
LTV. Inconsistent values require review. The model uses the requested principal,
rather than trusting a supplied prior sanctioned amount. APR is not recalculated
by this change.

Malformed API requests still receive HTTP 422. Missing business evidence such as
bureau score, age, income, interest rate or verification flags produces a recorded
manual-review response. Requested amount and tenure remain required request fields.

## Versioned model and policy

`rules/decision_policy.json` declares supported products and explicit default-risk
semantics. Each tenant/product must have an active [calibrated PD release](pd-serving.md)
with its own validated limit, target definition and fitted preprocessing. Product
support alone does not activate a model. Unsupported products require review.

The engine records the exact bundle/preprocessing hashes, deployment generation,
calibration method/cohort size, target horizon, reviewed PD policy evidence and
policy snapshot. Missing/corrupt/expired artifacts or changed controls require review;
there is no fallback to the old approval classifier. Soft compliance requires valid
structured output from a non-mock provider in live mode.

The API loads local `.env` configuration once without overriding the process
environment. Direct Python callers must configure their environment themselves.

PD explanations use the recorded score, PD limit, target and policy citations. Raw
legacy TreeSHAP does not attribute the separately calibrated model composition and
is explicitly unavailable for PD records; deterministic reasons remain available.
`1 - PD` is labelled non-default probability, never approval probability or a
repayment guarantee. `approval_probability` and its old `threshold` remain null
for v6; `default_probability` and `pd_threshold` carry the current values.

## API and audit guarantees

`decision_record` is required in evaluation responses. `decision`, `loan_eligible`,
`selected_model`, probabilities, notices and metadata must agree with it. Missing,
invalid or incorrectly associated internal records become manual review. Old
flat decision fields and generated explanation text cannot override the record.

The API commits `response.model_dump(mode="json")` as `raw_response`, and derives
audit outcome columns from that same response before returning HTTP 200. A failed
audit transaction returns HTTP 503 without a lending decision. This guarantees
response consistency with a committed record, not immutable storage or exactly-once
request delivery. The dashboard uses the configured API and no longer falls back
to unaudited local evaluations or an unrelated remote endpoint.
`compliance_result.evaluation_status` is `PASS` or `REVIEW`, matching the existing
audit status column; the overall decision uses `REVIEW_REQUIRED` for manual review.

The [human review workflow](human-review.md) implements assignment, role-based
actions, justified acceptance/overrides and evidence re-evaluation. Approval checks
fence the current PD release, consent and monitoring controls. Existing stored
audit rows are not rewritten; historical approval-score records require PD
re-evaluation before a new approval action.

## Validation

Run `python -m pytest tests/ -q`. Tests clear external credentials, disable external
network connections and use a temporary audit database. Coverage includes decision
threshold boundaries, missing evidence, inconsistent ratios, required-check errors,
malformed compliance output, optional attribution failure, conflicting legacy fields,
and exact equality of committed audit JSON with API responses for all three outcomes.

Cash-flow evidence must be imported through the [signed provider contract](cashflow-assessment.md).
The API overwrites internal tenant identity from authentication. No evidence or active
consent, inconsistent financial declarations or any failed stress requires review.
Financial ratios, hard policies, risk and model inputs use conservative verified
income/debt values. Historical v3 automated records remain readable; approval actions
still require the current mandatory checks and fresh consented evidence.

## Monitoring and the pages

New decisions require current version-matched monitoring evidence. See the
[fairness and monitoring guide](model-monitoring.md) for reviewed controls, drift
and subgroup diagnostics, latched cohort alerts and review routing. Observations,
alerts and public decisions share the audit transaction. Human approvals and
verified recourse fence the same control generation. Missing/stale monitoring
cannot become an automatic decision. Historical v3/v4 snapshots remain readable.

The [borrower and Loan Manager pages](investor-demo.md) are served at `/apply/` and
`/manager/`. The isolated synthetic runner provides a walkthrough without altering
production configuration. Synthetic records and exported notices carry their mode.
