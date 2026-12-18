# Loan Intelligence: fairness and model monitoring

The v6 authoritative decision engine adds mandatory `model_monitoring`. Automatic
approval/rejection requires a current reference matching the **exact model and
preprocessor versions**, reviewed lender monitoring controls, and no active
cohort alert or application reference-range concern. Missing configuration, stale
evidence, wrong versions and failed checks require review, preserving the score.

## What is measured

Subgroups can be configured for gender, age band, and their intersection. Missing
attributes remain UNKNOWN. They are audit dimensions, not new scoring inputs or
individual routing rules. A subgroup disparity alert holds the entire affected
tenant/product/model/preprocessor cohort; it never penalizes one group alone.

Reports show application counts, approval/review rates, Wilson 95% intervals,
model threshold recommendation rates **before** review holds, denominators and
sample sufficiency. Keeping model recommendations separate prevents a monitoring
hold from hiding the disparity it detected. Reference and live windows are never
used to fit group-specific thresholds. Unknown and undersized groups do not
establish comparable fairness. Default/nondefault outcome support is checked
separately before reporting good-capture, false-approval, accepted bad-rate and
amount-weighted bad-rate metrics. A rate difference is an investigation trigger,
not a legal finding, causal explanation or certification of fairness. The example
thresholds, including the 0.8 selection ratio, are illustrative lender controls;
they are not asserted Indian regulatory requirements.

Drift checks use fixed numeric bins and PSI, categorical Jensen–Shannon divergence,
explicit missingness changes and unseen-category buckets, plus a fixed ten-bin
score-distribution PSI. Numeric reference bounds also support per-case out-of-range
review. Drift uses **scored observations** with version-matched inputs; selection
and review diagnostics include unscored cases for the same product. Small scored
windows are labelled insufficient, regardless of the total application count.
No baseline silently learns from new traffic, including after an alert.

Current serving scores are calibrated **default probability**. Monitoring stores
that exact PD and its `PD <= limit` recommendation, preserving pre-review model
recommendations even when a case is held. References must declare
`DEFAULT_PROBABILITY` and exactly match the active release target, model and fitted
preprocessing hashes. All model input features must be covered by the monitoring
policy. Historical approval-score records remain readable without reinterpretation.
The locked final-test report also contains subgroup lending diagnostics; protected
audit attributes are excluded from model inputs.

## Build and approve a reference

1. Score an owner-approved historical reference cohort using the precise model
   and preprocessor being monitored. Use an approved training/development or
   validation cohort; do not adapt it to make the final test or live traffic pass.
2. Review `configs/monitoring_policy.example.json` for the actual product,
   sample support, privacy and risk appetite. Supported input features are listed
   in `monitoring/contracts.py`. Protected attributes are excluded from drift
   feature selection. The default profile is **DRAFT**, not enabled production policy.
3. Prepare a CSV containing the selected features and a `probability` column.
   Build an aggregate artifact with explicit timestamps, score semantics, source
   reference and version hashes:

```powershell
python -m pipeline.monitoring_baseline `
  --data scored-reference.csv --policy configs/monitoring_policy.example.json `
  --output monitoring-reference.json --version lender-reference-1 --product personal `
  --model-version 'sha256:EXACT_MODEL_HASH' `
  --preprocessing-version 'sha256:EXACT_PREPROCESSOR_HASH' `
  --source-ref 'approved-dataset:reference-1' `
  --reference-start '2025-01-01T00:00:00Z' `
  --reference-end '2025-07-01T00:00:00Z' `
  --valid-until '2027-01-01T00:00:00Z' `
  --score-semantics DEFAULT_PROBABILITY `
  --outcome-definition target.json
```

The CLI hashes the exact CSV, fixes bin boundaries/counts, checks population
totals, and creates a new file exclusively. It does not train a model or activate
anything. `target.json` must contain the active release's complete
`outcome_definition` object. New runtime activation rejects approval-label references
and requires the active calibrated PD release, matching calendar-month/DPD controls
and full model-feature coverage. Dataset source authenticity and representativeness
remain the data owner's review responsibility.

4. Add an applicable reviewed **LENDER_POLICY** binding `MONITORING_LIMITS` to
   the active [policy snapshot](policy-evidence.md). Its value hash must equal
   `digest(MonitorPolicy.model_validate_json(profile_text).model_dump(mode="json"))`.
   The complete validated profile, including defaults and version, is bound.
   Monitoring, ordinary policy, and cash-flow evidence must share the active
   snapshot/context. Threshold edits invalidate the old binding.
5. A supervisor registers `POST /api/v1/monitoring/baselines` with the artifact,
   policy, unique `request_id`, meaningful `justification` and `evidence_refs`.
   The server records the reviewer and an immutable artifact/profile checksum.
6. Activate with `POST /api/v1/monitoring/deployments/activate` using `baseline_id`,
   `expected_generation` (0 for new scope), and the same command audit fields.
   Replacing a baseline increments its generation and resets report freshness;
   existing alerts stay latched and require evidenced resolution.

## Runtime and APIs

All routes use existing bearer identities and tenant isolation. Other tenants'
identifiers return 404. Configuration/alert resolution requires supervisor role;
integrators can trigger scheduled runs and import outcomes. Reviewers/auditors can
read reports, alerts and governance history. No outbound emails or messages are sent.

| Route | Purpose |
| --- | --- |
| `GET /api/v1/monitoring` | Deployment, reference metadata, policy, generation, current report and open alerts. |
| `GET /api/v1/monitoring/alerts` | Up to 200 recent alerts, including resolved history. |
| `GET /api/v1/monitoring/reports/{id}` | Immutable report, input hash and source observation IDs. |
| `GET /api/v1/monitoring/events` | Up to 100 configuration/run/resolution/outcome command audit events. |
| `POST /api/v1/monitoring/runs` | Fresh cohort report; requires deployment ID, expected generation and command audit fields. |
| `POST /api/v1/monitoring/alerts/{id}/resolve` | Supervisor resolution with fresh clean-report ID, expected generation, justification and remediation evidence. |
| `POST /api/v1/monitoring/outcomes` | Matured observed booked-loan label, linked to its recorded approval, source and exact configured horizon. |

Every evaluation/re-evaluation records an immutable observation in its audit
transaction. A subject pointer selects one current observation per application,
so retries and review actions do not multiply applicants. Unchanged feature/score
snapshots preserve their cohort observation time. Human final decisions and raw
model threshold recommendations remain distinguishable. Reports retain input
hashes, exact baseline/profile/snapshot identities and observation IDs. Raw bank
transactions never enter monitoring tables.

Decision commits refresh reports after the reviewed minimum sample/batch sizes.
Use an authenticated external scheduler to call `/monitoring/runs` during quiet
periods; there is no silently running background scheduler. After the maximum
report age, automation fails closed until reports are refreshed and cases
re-evaluated. Initial WARMING_UP is explicitly labelled and does not establish
fairness; only a reviewed reference and individual controls support that state.
Outcome arrival alone does not trigger a run; schedule one to assess new labels.

Blocking report findings create latched alerts and append `MONITORING_HOLD`
events/new review snapshots to matching **unresolved** cases. Original audit rows
are preserved. Final human decisions are historical and are not retroactively
rewritten. New evaluations, human approval and verified recourse fence deployment
generation and live alerts in their commit transactions. Races produce review or
an explicit retry, not an approval under outdated controls. Alert/report/case
changes roll back together if the decision audit fails.

Resolution requires the latest fresh, sufficiently sized clean report under the
current baseline, adequate scored support for drift, and comparable group/outcome
support for the relevant subgroup alert. Acknowledging a warning is not resolution.
Removing a subgroup or suppressing all samples cannot clear its alert. Resolution
records actor, justification, evidence and a new control generation. Held cases
stay in review and need fresh evaluation before approval; supervisors cannot
override unresolved mandatory checks.

## Outcome integrity and practical limits

Outcome imports require a known live approval that authorized booking, a booking
time on/after it, complete observation through the configured horizon and matching DPD definition, and no
future dates. Unknown, rejected, scenario and immature loans cannot become
manufactured good/default labels. PD imports specify `horizon_months` matching the recorded origination target
(for the demo, 90+ DPD within 12 calendar months), with complete calendar maturity,
including leap years and month-end clamping. Historical day-based outcomes remain
separate. Delayed labels validate against the booking record even after the
release expires. Configure/review this definition and preserve the source reference. Labels are immutable through this API; corrections
need a controlled audited data-repair process. Reports use them only for the exact
origination feature/score/model basis. A later re-evaluation's changed inputs cannot
borrow an earlier loan's label. Unbooked borrower outcomes remain unknown; these
metrics are not reject inference or an all-applicant causal fairness estimate.

Window/group point estimates can still be noisy or confounded. Wilson intervals
describe selection-rate sampling uncertainty; there is no multiple-testing or
causal adjustment. Missing protected attributes limit what can be assessed. The
model requires independent protected-feature/proxy review and real-data validation. Configure collection permissions, privacy retention,
reference representativeness, drift thresholds and operational investigation
procedures before production rollout. Baseline checksums detect changes; supervisor
authentication/source review provide authorization, not cryptographic data-owner
attestation. Historical v3/v4 decision snapshots retain their original read contract;
new v6 decisions require monitoring evidence.
