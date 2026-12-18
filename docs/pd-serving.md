# Calibrated default-risk serving

The v6 engine serves a `PDModelBundle`: its fitted feature preparation, classifier
and separately fitted sigmoid/isotonic calibrator. Class 1 means default under the
recorded DPD and calendar-month definition. Approval requires **PD <= PD limit**
and every mandatory check passing. Failed/missing evidence, deployment, calibration,
policy or monitoring checks require manual review. There is no approval-classifier
fallback and no conversion of the old approval score into PD.

## Package a validated run

Complete [training and locked final testing](real-data-training.md), then:

```powershell
python -m pipeline.release_pd --run artifacts/real_loan_runs/personal-v1 `
  --reviewed-by lender-model-reviewer --evidence-ref model-review:personal-v1 `
  --justification 'Reviewed target, calibration, validation and product suitability.'
```

The command prints the release ID, digest, mode and validation-selected limit.
It refuses infeasible policies or failed final-test point-estimate constraints.
Packaging checks the source archive, development report and model hashes. It
copies the model, manifest and final report into a new immutable registry directory,
defaulting to `artifacts/pd_releases`. `PD_RELEASE_ROOT` is server configuration;
relative paths resolve against the repository. Releases expire after 30 days by
default. Renew with a newly reviewed release rather than editing an old package.

Only trusted local administrators may populate this registry: joblib deserialization
can execute Python code. Digests provide integrity, not independent source
attestation. HTTP callers supply a release ID, never a filesystem path or model
upload. Serving verifies release/report/model hashes, exact core package versions,
Python major/minor, target, feature contract, calibration and validity before use.

## Review policy and activate

In the active [policy snapshot](policy-evidence.md), add an applicable reviewed
**LENDER_POLICY** binding for `PD_DECISION_POLICY`. Its value is:

```json
{
  "release_sha256": "RELEASE_ENVELOPE_DIGEST",
  "pd_threshold": 0.2,
  "outcome_definition": {
    "column": "default_90dpd_12m",
    "dpd_threshold": 90,
    "horizon_months": 12,
    "positive_class": 1,
    "description": "COPY THE EXACT RELEASE TARGET DESCRIPTION"
  },
  "score_semantics": "DEFAULT_PROBABILITY"
}
```

Replace every illustrative value with the exact release metadata, then bind its
canonical value digest. `api.routes.models.pd_policy_values` creates this value
without manually reconstructing it. This is lender risk appetite, not an RBI PD cap.
The PD evidence must share the application policy snapshot and context.

An authenticated supervisor calls `POST /api/v1/models/pd/activate`:

```json
{
  "request_id": "unique-command-id",
  "release_id": "PACKAGED_RELEASE_ID",
  "expected_generation": 0,
  "justification": "Reviewed model validation and product deployment controls.",
  "evidence_ref": "model-review:personal-v1"
}
```

Generation 0 creates the tenant/product deployment. Replacement requires its
current generation from `GET /api/v1/models/pd`. Commands are idempotent and record
actor, evidence and justification. Activate a [monitoring reference](model-monitoring.md)
covering **all configured model features**, the exact model/preprocessing versions,
`DEFAULT_PROBABILITY` and target. Until matching controls exist, decisions require
review. Separate product releases are required; a personal-loan run cannot authorize
another product.

## Decision, review and monitoring consistency

`DecisionRecord` stores `default_probability`, `pd_threshold`, target, calibration,
release/run IDs, model/preprocessing hashes and deployment generation. Public API,
notices, technical memo, audit JSON, review and monitoring derive their values from
this record. For current scores, `approval_probability` and the old `threshold` are
null. XAI probability keys are `default` and `non_default`; `1 - PD` is not an
approval probability or a repayment guarantee. Legacy raw TreeSHAP is explicitly
unavailable because it does not explain the calibrated composition.

Decision commits recheck the release generation, artifact, validity and policy.
A release change between scoring and commit becomes `REVIEW_REQUIRED` with
`PD_DEPLOYMENT_CHANGED`, preserving the scored provenance. Human approval and
verified recourse also fence the release, consent and monitoring controls. A stale
approval action returns a conflict and requires re-evaluation. Existing v3-v5 records
retain their original approval-score meaning; new human approvals require PD
re-evaluation. Outcome imports use the recorded booking target, so genuine delayed
performance evidence remains importable after the old release expires.

## Synthetic demonstration and real lending

`python -m demo.run` trains 8,000 reproducible simulated default outcomes across
training, calibration, validation and untouched later testing. It packages and
activates the resulting `SYNTHETIC_DEMO` release only inside its isolated process.
The reference uses validation rows, never final-test scores. Live mode rejects it.

No real lender data was supplied. The public [UCI credit-card dataset](https://archive.ics.uci.edu/dataset/350/default+of+credit+card+clients)
has a different product, currency and next-month repayment target; it was not used
as evidence for this project's personal-loan horizon. Synthetic metrics establish
software behavior only. Real activation still needs authentic application-time
features and mature outcomes, source/target review, representative independent
validation, calibrated risk appetite and operational controls.
