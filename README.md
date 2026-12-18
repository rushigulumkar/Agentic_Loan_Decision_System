# Loan Intelligence

A lending decision and operator workflow built around one authoritative decision record. API outcomes, borrower notices, technical explanations, review cases and audit records share that record.

Automatic approval requires all mandatory checks to pass and **calibrated probability of default (PD) <= the reviewed PD limit**. A higher PD produces a model rejection only after those checks pass. Missing evidence, failed checks, stale controls or an unavailable model produce `REVIEW_REQUIRED`.

The working investor demo uses a fitted, separately calibrated model trained on **synthetic default outcomes**. It is not validated for real lending. Historical synthetic approval classifiers are no longer used by the decision engine. Earlier prototype accuracy, latency and regulatory-compliance claims are not evidence for this release.

## Run the investor demo

```powershell
python -m pip install -r requirements.txt
python -m pip install -r requirements-training.txt
python -m demo.run --port 8765
```

Open the [borrower page](http://127.0.0.1:8765/apply/) and the [Loan Manager page](http://127.0.0.1:8765/manager/). Each launch trains and validates the reproducible synthetic PD model, creates an isolated local database and seeds four borrower applications (auto-approved, two needing review, auto-rejected) through the borrower page API. On Windows, `./Start-InvestorDemo.ps1 -Port 8765 -Background` starts a hidden local worker.

Borrowers apply in four steps and track their application with an ID and PIN. The single Loan Manager sees a live dashboard (applied, in process, auto-approved, auto-rejected with reasons, needs review with reasons, manager decisions), inspects every check and timeline, approves or rejects, asks the borrower for information, offers verified new terms and resumes automation after a drift hold. `render.yaml` configures a separate public synthetic demo from branch `Main`, served by `python -m demo.hosted`. The [walkthrough](docs/investor-demo.md) explains the scenarios and local-only demo credentials.

## Current implementation

| Capability | Guide |
| --- | --- |
| Authoritative v6 decision, required evidence and audit consistency | [Decision engine](docs/decision-engine.md) |
| Calibrated PD release packaging, supervised activation and version fencing | [PD serving](docs/pd-serving.md) |
| Time splits, leakage checks, calibration and lending metrics | [Training and validation](docs/real-data-training.md) |
| Versioned RBI and lender evidence with dates, citations and scope | [Policy evidence](docs/policy-evidence.md) |
| Review queue, role permissions, justified acceptance/overrides and re-evaluation | [Human review](docs/human-review.md) |
| Re-evaluated amount, tenure and quoted debt-payoff alternatives | [Borrower recourse](docs/borrower-recourse.md) |
| Consented statements, verified income/debt and affordability stresses | [Cash-flow assessment](docs/cashflow-assessment.md) |
| Subgroup diagnostics, full model-feature drift, PD drift and cohort holds | [Monitoring](docs/model-monitoring.md) |
| Borrower page and Loan Manager page | [Demo and pages](docs/investor-demo.md) |

## Real integration

Run `uvicorn api.app:app --host 127.0.0.1 --port 8000` and open `/apply/`, `/manager/` or `/docs`. Set `APPLICANT_TENANT_ID` to open the borrower page. Configure authenticated roles, the audit database, trusted provider bridge and reviewed lender/policy evidence. Train on a lender-reviewed outcome extract, evaluate the locked final test, package and explicitly activate a matching product release and monitoring reference. Training never activates a model automatically.

Live mode rejects synthetic releases. A checksum establishes artifact consistency, not source authenticity or lender approval. The synthetic default generator, policy fixtures and demo statements establish software behavior only. KYC/KFS/PEP assertions need actual provider integrations. Neither a model score nor subgroup diagnostics certify regulatory compliance.

Historical v3-v5 approval-score records retain their original semantics; new human approvals require re-evaluation under current PD controls. Raw legacy SHAP does not explain the calibrated model composition, so PD decisions provide deterministic evidence/reason explanations and explicitly mark attribution unavailable.

## Verify

```powershell
python -m pytest tests/ -q
python -m demo.smoke --url http://127.0.0.1:8765
```

The smoke workflow changes only an identified local synthetic session. Restart afterward for a clean presentation. See [deployment configuration](DEPLOYMENT.md) and [license](LICENSE).
