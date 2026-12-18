# Consented cash-flow assessment

The v4 engine requires authenticated provider evidence and active, purpose-bound
consent before automated approval or rejection. A failed or unavailable check
creates a review response with explicit reason codes. Cash-flow policy is lender
policy, with its own reviewed source citations, effective dates and product scope.

## Provider and consent boundary

This implementation supplies a signed import contract, not a live bank or Account
Aggregator connector. Connect a trusted provider bridge that obtains borrower
authorization, authenticates account ownership, fetches authorized account data,
and categorizes transactions. The bridge must attest the borrower subject,
authorized accounts, purpose, coverage and completeness. A borrower authorization
receipt remains in the provider system; its opaque reference is recorded locally.
The API verifies provider attestations and scope, not the provider's upstream
identity checks or the legal sufficiency of its consent-capture interface.

Configure independent server secrets in `CASHFLOW_PROVIDER_KEYS`, a JSON object
mapping provider IDs to random secrets of at least 32 characters. Share each
secret only with its trusted provider bridge. These are separate from integrator
bearer credentials; borrowers, dashboards and ordinary API clients must never
possess provider signing secrets. Missing or untrusted keys fail closed. HMAC
authenticates the bridge; it is not a borrower digital signature or third-party
nonrepudiation service. Rotate keys with a controlled evidence refresh: removing
an old key blocks further use of statements and receipts signed with that key.

All endpoints require the existing bearer authentication:

| Endpoint | Roles | Behavior |
| --- | --- | --- |
| `POST /api/v1/cashflow/consents` | integrator | Register a signed consent receipt; tenant/request ID idempotency; changed content returns 409. |
| `GET /api/v1/cashflow/consents/{id}` | integrator, reviewer, supervisor, auditor | Current metadata and active/revoked/expired state within the caller's tenant. |
| `POST /api/v1/cashflow/consents/{id}/revoke` | integrator, reviewer, supervisor | Revoke once, increment version, record actor/time; retries return the same revocation. |
| `POST /api/v1/cashflow/statements` | integrator | Import a signed statement under active consent; provider statement ID cannot be reused with changed content. |

`Grant` in `api/routes/cashflow.py` defines the receipt request. Supply `request_id`,
`tenant_id`, opaque `subject_id`, `provider_id`, purpose `CREDIT_UNDERWRITING`,
`consent_evidence_ref`, exact `account_refs`, `data_start`, `data_end` and
`expires_at`. Use timezone-aware timestamps and UTC midnight data boundaries.
Coverage is `[data_start, data_end)`. New grants cover historical data, expire
within 90 days, and never backdate their server-recorded grant time. This lifetime
cap is an application control, not an asserted RBI requirement. Additional
accounts or changed scope require a new receipt; revocation cannot be undone.

Sign the **validated model's** `model_dump(mode="json")` using sorted JSON keys,
compact separators `(',', ':')`, `ensure_ascii=False`, UTF-8, HMAC-SHA256 and a
lowercase hexadecimal signature. Send `X-Consent-Signature` for grants and
`X-Provider-Signature` for statements. The bridge can use:

```python
from agents.cashflow import Statement, provider_signature
from api.routes.cashflow import Grant

receipt = Grant.model_validate(receipt_payload)
receipt_headers = {"X-Consent-Signature": provider_signature(receipt, bridge_secret)}
# POST receipt.model_dump(mode="json") and receipt_headers through authenticated HTTPS.
# Wait for the returned consent_id before collecting the statement.
statement = Statement.model_validate(provider_payload)
statement_headers = {"X-Provider-Signature": provider_signature(statement, bridge_secret)}
# POST statement.model_dump(mode="json") and statement_headers.
```

`Statement` requires `provider_id`, unique `provider_statement_id`, tenant/subject/
consent IDs, exact authorized account references, exclusive date coverage, aware
`fetched_at`, `currency="INR"`, `coverage_complete`, and transactions. Each
transaction has unique `transaction_id`, `account_ref`, `posted_on`, `direction`
(`CREDIT`/`DEBIT`), positive finite `amount_inr`, category, and opaque stable
`counterparty_ref`. Categories and direction constraints are defined in
`agents/cashflow.py`. Account references must be non-identifying provider tokens.
Duplicate IDs, out-of-window/account transactions, invalid categories, forged
signatures, wrong borrower/tenant/provider, stale collection and expired/revoked
consent cannot establish verified evidence. `fetched_at` must fall after the
server grant and before expiry. Signed coverage must exactly cover the authorized
account set; completeness does not prove that the borrower disclosed every
account or off-account commitment.

Both collection age and the latest covered transaction date must meet the freshness
limit; a newly fetched old statement cannot qualify as current evidence.

The response supplies `evidence_id` and canonical payload SHA-256. Include these
application fields in evaluation or corrected-evidence re-evaluation:

```json
{
  "borrower_subject_id": "opaque-provider-borrower-id",
  "cashflow_evidence_id": "returned-evidence-id",
  "essential_monthly_expenses_inr": 30000
}
```

Supply all ordinary loan and verification fields as well. Internal tenant context
comes from authentication. A reference alone never confers permission. Direct
orchestrator callers are trusted server code and must supply `_tenant_id`; public
API callers cannot choose it.
Once a review case has a borrower subject ID, re-evaluation cannot replace or
remove it. Correcting a mistaken borrower identity requires a new application.
The integrator remains responsible for linking that provider subject to the
application's KYC identity; this change does not add an external KYC connector.

## Calculation and reviewed limits

`rules/cashflow_policy.json` contains illustrative limits requiring lender review.
For every enabled product, the same approved snapshot as the ordinary loan rules
must contain an applicable `LENDER_POLICY` binding named `CASHFLOW_LIMITS` whose
value hash matches the entire validated profile, including its version:

```python
from agents.cashflow import Limits
from agents.decision_engine import ROOT
from rules.policy_evidence import digest
profile = Limits.model_validate_json((ROOT / "rules/cashflow_policy.json").read_text())
print(digest(profile.model_dump(mode="json")))
```

Use the [policy evidence workflow](policy-evidence.md) to supply actual source
documents and reviewed bindings. No such reviewed policy ships enabled. The
initial profile uses three complete UTC calendar months, seven-day statement
freshness, 5% declared-income tolerance, INR 100 obligation discrepancy tolerance,
income CV at most 0.25, INR 10,000 living-expense floor, INR 5,000 minimum surplus,
50% maximum FOIR, a 20% income reduction and a two-percentage-point annual rate
increase. These values are configurable lender assumptions, not validated lending
recommendations or regulatory limits. All products currently share this profile;
per-product bindings authorize its use independently.

- Recurring salary/business credits must occur from the same opaque source in
  every required month. Use the lowest monthly recurring total, capped by declared
  income. Exclude transfers, refunds, loan proceeds and other unverified credits.
  Check dispersion and discrepancies; irregular or uncertain income needs review.
- Group debt payments by creditor, retain each creditor's largest observed monthly
  payment, and sum them. Current partial-month debts also count. Use the higher of
  this observed floor and declared obligations. A one-off payment is conservatively
  retained until a reviewer obtains better evidence; no debt disappearance is assumed.
- Use the highest observed monthly essential/other expense and cash-withdrawal
  total, the declared living expenses, or the policy floor, whichever is greatest.
  Include current partial-month expenses if they already exceed full-month totals.
  Debt payments remain separate from expenses. Declared off-account debts and
  expenses remain required; categorization/completeness depend on the trusted bridge.
- Disposable income before the new EMI is verified income minus retained debt
  payments minus living expenses. Recompute EMI/FOIR/LTV and re-run hard policies
  using the conservative financial values, then feed those values to risk/model steps.
- Test BASE, INCOME_SHOCK, RATE_SHOCK and COMBINED. Every scenario must meet both
  minimum disposable income after EMI and maximum debt-plus-EMI FOIR. EMI supports
  zero-rate loans. The rate shock is a hypothetical resilience test, including for
  fixed-rate proposals; it does not predict contractual repricing. Fees, future
  income trends, dependants and refinancing costs are not inferred from transactions.

## Review, audit and operational behavior

The immutable record embeds aggregate monthly evidence, retained obligations,
disposable income, all stress outcomes, exact policy limits/citations, consent ID/
version, statement ID/hash and assessment time. Borrower and technical explanations
render those same recorded results. Review cases retain their original response
and every re-evaluation's full new snapshot. Failed coverage, consent, income,
obligation or affordability checks produce reason codes in the review response;
they never create synthetic approvals or automatic rejections.

Revocation blocks new processing immediately when checked, and consent version/
validity is fenced with a database write lock in the decision, re-evaluation,
approval and verified-recourse persistence transactions. Revocation and decision
commit therefore serialize; a committed decision remains a historical assessment,
not a continuing consent authorization. A change during scoring yields a canonical
review response. Human approval rechecks receipt integrity, live consent, statement
freshness, reviewed profile bindings and the active policy snapshot. Approval
cannot override missing/failed mandatory cash-flow checks. Request corrected
evidence, claim the case, and re-evaluate with justification and evidence references.

Raw statements and signed receipts live in dedicated database tables, excluded
from LLM prompts, decision payloads and review UI. Aggregate outputs retain opaque
creditor references. Use deployment database access controls, encryption, backups,
and an approved retention/deletion process for sensitive provider evidence. This
change does not implement key management, encrypted payload storage, automatic
retention purge, a borrower consent portal, or a live provider fetch service.
Configure these operations and validate bridge categorization and real lending
outcomes before production use. Revocation preserves historical audits rather
than silently deleting/reinterpreting them. Completed idempotent requests/reports
replay their original snapshots; fresh consent status is a separate read/check.

`init_db()` creates the two additive evidence/consent tables. Existing audit data
is preserved. Offline coverage is in `tests/test_cashflow.py`; tests use signed
synthetic statements and reviewed fixture policies, with external networking disabled.
