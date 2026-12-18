# Verified borrower recourse

Recourse is a bounded search over hypothetical changes to requested principal,
repayment tenure and existing monthly obligations after documented whole-debt
settlement. A proposed option is returned only when its complete authoritative
engine evaluation is APPROVED, every required check passes, its financial metrics
match the scenario calculation, and its policy evidence matches the reviewed search
profile. No LLM generates eligibility, modifies borrower facts, or invents payoff costs.

## Scope and policy evidence

`rules/recourse_policy.json` defines versioned search constraints. The initial profile
is personal loans, with illustrative limits that are not approved lending guidance.
Other products require their own reviewed profile. To enable a profile, the same
active policy snapshot used by the decision engine must contain an approved
LENDER_POLICY binding with rule `RECOURSE_LIMITS`, matching product/context, and
this value digest:

```python
from agents.recourse import load_policy
from rules.policy_evidence import digest
limits = load_policy().products["personal"]
print(digest(limits.model_dump(mode="json")))
```

Register the binding and its exact source citations using the policy evidence workflow.
The snapshot must also support the ordinary executable loan rules. No reviewed limits
or incomplete evidence produces a blocked report rather than a proposed approval.
The profile controls minimum principal, amount increments, tenure extensions/maximum,
age-at-maturity estimate, maximum FOIR, minimum monthly surplus and payoff-quote age.
These are lender constraints, not automatically asserted RBI regulations.

## Search and verification

The search keeps income, age, gender, bureau score/history, collateral, screening and
verification facts fixed. It changes only principal, tenure and quoted released monthly
obligations. Stale EMI, FOIR, LTV, sanctioned amount and APR fields are removed from
candidates. EMI/FOIR/LTV are recalculated by the same normalizer used by live evaluation;
revised contractual APR/KFS still require a fresh lender quote.

Candidates use the current amount, fractions of that amount, the amount affordable
under the reviewed limits and fractions of that affordable amount, rounded down to the
configured step. Configured tenure extensions and combinations of up to four complete
payoffs are considered. Minimum useful net proceeds, requested EMI ceiling, cash reserve,
FOIR, surplus, tenure and estimated age at maturity prune infeasible plans. Pruning is
not an eligibility decision: every returned option still runs the complete pipeline.

Strategies are interleaved so amount, tenure and payoff alternatives can be checked
within the default 12-evaluation/6-option budget. Ranking prefers fewer changed fields
and higher retained funding within each strategy. It is not a global minimum-cost or
exhaustive optimizer; no result means no verified option in this bounded search.
An 80-second soft budget stops further calls between candidates; the API waits at most
90 seconds. A provider call already running in a worker cannot be cancelled, but a
late return cannot persist a timed-out report.

Verified options have `status=VERIFIED_CONDITIONAL`. Each verification decision has
`purpose=RECOURSE_SCENARIO`; its notice explicitly identifies a hypothetical scenario.
These are not sanctioned loans, executed payoffs, or changes to the current decision.
Model/preprocessor/policy changes between scored candidates invalidate the search's
options. Policy snapshot/context drift also invalidates options. Final human decisions
require reviewer-led reassessment rather than automatic recourse suggestions.

## Debt settlement evidence

A payoff quote must specify a distinct debt ID, full settlement amount, prepayment fee,
monthly payment that will actually be released, quote date, evidence reference and an
explicit caller-verification assertion. It must be current under the lender profile.
Duplicate debt IDs, future/old quotes and unverified quotes cannot free payment capacity.
Total released payments cannot exceed recorded existing obligations.

Settlement cost plus prepayment fees must fit independently available cash after the
borrower's reserve. Proposed new-loan proceeds do not fund these payoffs in the search.
A cash evidence reference is required for payoff scenarios. Paying part of a balance
is never assumed to reduce EMI proportionally. `verified_by_caller` and the cash reference
are upstream assertions, not independent checks of bank statements or funds transfer.
Actual payment, closure and updated obligation/bureau evidence remain conditions.

## Cost explanation

Inputs must contain explicit processing fees and other charges, including confirmed
zeroes. Missing fees return PRICING_EVIDENCE_REQUIRED rather than treating charges as
known zero. The scenario holds nominal rate and absolute fees constant and assumes
fees are deducted from disbursement. Cost output includes:

- EMI, FOIR and remaining monthly surplus.
- Net disbursement after fees and reduction in requested funding.
- Estimated instalment total, interest, fees and total cost of new credit.
- Debt-settlement/prepayment cash needed and quoted monthly payment released.
- Change in estimated new-loan interest versus the original terms.

Longer-tenure options explicitly disclose increased interest when applicable. Floating
rate resets, revised lender pricing, instalment rounding and unknown existing-debt
lifetime interest savings are not modeled. Age at maturity uses the supplied age-in-years
estimate; exact birth date and contractual maturity need lender confirmation. Costs
are estimates, not a contractual APR calculation or complete wealth/NPV comparison.

Every option requires a revised quote/APR/KFS, reconfirmed income, bureau, identity,
policy and pricing, and a fresh live assessment. A payoff option additionally requires
independent cash and actual closure/EMI-release proof. Existing verification flags are
held fixed as scenario assumptions; they do not certify a new KFS has already been issued.
No option automatically changes an application, approves a disbursement or pays a debt.

## API and persistence

`POST /api/v1/review-cases/{application_id}/recourse` permits integrator, reviewer and
supervisor roles within the case's tenant. Example body:

```json
{
  "request_id": "unique-recourse-request-001",
  "expected_version": 1,
  "minimum_net_disbursement_inr": 100000,
  "maximum_monthly_emi_inr": 15000,
  "available_cash_inr": 60000,
  "minimum_cash_reserve_inr": 10000,
  "cash_evidence_ref": "statement:verified-cash-001",
  "debt_payoffs": [{
    "debt_id": "existing-loan-001",
    "settlement_amount_inr": 49000,
    "prepayment_fee_inr": 1000,
    "released_monthly_payment_inr": 5000,
    "quoted_on": "2026-12-16",
    "evidence_ref": "payoff-quote:001",
    "verified_by_caller": true
  }]
}
```

Use the actual current quote date; example dates and amounts are illustrative. The
endpoint checks the case version again before commit and records an immutable report
in the additive `recourse_runs` table. It stores the actor, original application/response,
request/constraints, base version, policy identity, all trial inputs and verification
responses, rejected/unresolved reason codes and selected conditional options.

The current case, human-review events and original decision audit are untouched. Exact
completed replays return the same report; a reused request ID with a different body,
actor or application returns 409. Concurrent duplicates can compute twice but commit
only one report. Timeout/storage failures return 503 without delivering options.

`GET /api/v1/review-cases/{application_id}/recourse` lists the latest 50 reports.
`GET /api/v1/review-cases/{application_id}/recourse/{run_id}` retrieves one. Auditor
accounts can read but cannot generate reports. All reads and writes enforce tenant
scope. Compare `base_version` with the current case before using a historical report;
a cached report does not become a fresh assessment on replay.

The Loan Manager page's **Offer new terms** runs this search and lists the verified
options; the manager sends one to the borrower, whose acceptance re-evaluates the case
with that scenario and returns it to the manager for a decision. A reviewer can use the ordinary re-evaluation
workflow after real conditions are satisfied, with updated evidence and justification.
There is deliberately no automatic 'apply hypothetical payoff' operation.

## Validation

Run `python -m pytest tests/test_recourse.py -q` or the full suite. Tests cover cost
arithmetic including zero interest, immutable borrower facts, longer-term interest,
cash/quote limits, missing evidence and pricing, policy failures, artifact drift,
real local model/rule/preprocessor candidate verification with synthetic reviewed
policy fixtures, tenant isolation, persisted replay and unchanged live decisions.
No real borrower payoffs, revised lender offers or external verification were executed.

## Consented cash-flow checks

Every candidate also runs current consent, authenticated income/debt/expense
verification and all affordability stresses. Final option costs use the engine
verified financial basis; monthly surplus includes living expenses and the report
shows minimum stressed surplus. A payoff quote cannot erase bank-observed debt.
An obligation reduction below that floor remains a review scenario until updated
authenticated evidence establishes its release; no verified option bypasses this.
The API rechecks and fences consent before persisting verified options.
Historical recourse reports are snapshots, not evidence of current consent validity.
