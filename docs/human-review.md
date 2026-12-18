# Human review workflow

Every new evaluation atomically records the original decision, creates a tenant-owned
case and completes its idempotency reservation. `REVIEW_REQUIRED` enters `OPEN`;
completed automated recommendations enter `AUTO_DECIDED`. Automatic lending behavior
is preserved: optional human acceptance is not a mandatory sign-off gate for all loans.

## Authentication and roles

Financial endpoints require `Authorization: Bearer <token>`. Configure server-owned
identities using `LOAN_API_IDENTITIES`, a JSON array of records:

```json
[{"token_sha256":"<64 lowercase SHA-256 hex characters>","user_id":"reviewer-123","tenant_id":"lender-team-1","roles":["reviewer"]}]
```

Generate a high-entropy credential with Python `secrets.token_urlsafe(32)`, give the
credential to its intended client/operator, and configure only its SHA-256 digest on
the API. Grant separate credentials to people and services. Missing/malformed server
configuration fails closed. Replace/remove hashes to rotate/revoke credentials.
Configure production transport with HTTPS. This is bearer credential authentication,
not an SSO, MFA or identity-provisioning service.

| Role | Permissions within its tenant |
| --- | --- |
| integrator | Evaluate applications and retrieve current application decisions |
| reviewer | Queue/detail/history, claim/release, request information, re-evaluate, accept unchanged completed recommendations |
| supervisor | Reviewer permissions plus justified override and takeover of another reviewer's case |
| auditor | Queue, full case/action history and current decisions; no mutations |

Roles can be combined. Tenant and actor identities always come from authentication,
never request fields. Other tenants' IDs return 404. Business data cannot be read
through unauthenticated history/stats. Metadata health endpoints remain public.
The policy snapshot/lender configuration remains deployment-scoped; tenant isolation
does not automatically configure distinct regulatory profiles for multiple lenders.

## API workflow

- `GET /api/v1/review-cases?status=OPEN&offset=0&limit=50` lists the queue.
- `GET /api/v1/review-cases/{application_id}` returns current/original responses,
  application evidence, reason codes, policy citations and chronological action history.
- `POST /api/v1/review-cases/{application_id}/actions` records an action.
- `POST /api/v1/review-cases/{application_id}/reevaluate` checks corrected evidence.
- `GET /api/v1/applications/{application_id}/decision` returns the current authoritative
  response for integration, including any completed human decision.

Example claim:

```json
{"request_id":"client-generated-unique-action-001","expected_version":1,"action":"CLAIM",
 "justification":"Taking responsibility for the missing income evidence.",
 "reason_codes":["INCOME_VERIFICATION"],"evidence_refs":["document:income-123"]}
```

After claiming, use the returned version for the next action. Actions are:

| Action | Result |
| --- | --- |
| CLAIM | Assign to the caller and enter IN_REVIEW; cannot steal another assignment |
| TAKE_OVER | Supervisor-only assignment to the caller, with justification and audit event |
| RELEASE | Return to OPEN, clearing assignment |
| REQUEST_INFORMATION | Retain assignment and enter INFORMATION_REQUIRED |
| ACCEPT | Resolve with the current APPROVED/REJECTED recommendation, without changing its outcome |
| OVERRIDE | Supervisor resolves with an explicit APPROVED/REJECTED outcome |

All actions require a meaningful justification and uppercase reason codes. Mutations
other than claim/takeover require assignment to the caller. Resolved cases cannot be
edited through this workflow. A pending review cannot be accepted as a final lending
decision. Approval overrides require every mandatory check to have passed; they cannot
waive missing evidence or failed regulatory/policy checks. Supervisor rejection can
resolve an incomplete review without inventing a model probability. Approval also
requires a same-UTC-day assessment and, when present, still-applicable policy evidence
matching the active snapshot. Re-evaluate stale or changed evidence first.

Re-evaluation accepts `request_id`, `expected_version`, `justification`, `reason_codes`,
nonempty `evidence_refs`, and an `application` conforming to the evaluation schema. It
runs the existing authoritative engine under the same application ID and records the
corrected application snapshot. It retains assignment and IN_REVIEW status for the
reviewer to accept the new recommendation. Document reference IDs are recorded
attestations; this change does not upload documents or independently verify external
KYC/income sources.

## Decision and audit integrity

A human disposition creates a new immutable decision record with `decision_source=HUMAN`,
actor, tenant, action, justification, evidence references and parent decision ID.
Explanations and the public response are rendered from that record. The original score
and failed checks are retained; a human threshold override never rewrites the score.
Original automated audit rows remain unchanged. Review events store actor roles,
before/after versions, application evidence, reason codes and resulting response.
The case's current response and its event commit in one transaction. App-level event
history is append-only; this is not tamper-proof storage against database administrators.

## Reliable integration

Supply `Idempotency-Key` (8-128 characters) on evaluations and preserve it with the
unchanged request body across retries. A committed replay returns the exact original
response, with one committed audit row and case. A changed body with the same key
returns 409. Keys are tenant-scoped. Omitting the header remains supported for older
clients but creates a new request and cannot deduplicate client retries.

Pending evaluations return 409 with `Retry-After: 5`. Reservations have a 120-second
lease; an expired reservation can be reclaimed. A fencing token prevents a superseded
worker from committing another result. Inference may repeat after recovery, but only
one reserved result can commit. Pipeline waiting is bounded at 90 seconds; failure
produces a recorded manual-review response. Worker thread cancellation does not stop
an already-running provider request; its late return cannot persist a second decision.
A database failure returns 503 without a decision; retry with the same key.

Review action and re-evaluation bodies require a unique `request_id`. Replays return
that action's original result; changing the body or actor under the same ID returns
409. Case updates use compare-and-swap on `expected_version`, so concurrent/stale
reviewers cannot overwrite each other. Retry transient failures with the same ID;
reload after a stale-version conflict. The UI retains pending request IDs for retries.

Configured PostgreSQL failures no longer redirect audits to a different SQLite database.
Production requires DATABASE_URL or an explicitly configured SQLITE_PATH on suitable
persistent storage. New workflow tables are additive and created by `init_db`:
`review_cases`, `review_events`, `evaluation_requests`. Older audit rows without known
tenant ownership are preserved and are not automatically exposed or backfilled into
tenant queues. A controlled ownership migration is needed for those historical rows.

## Loan Manager page

The review queue is the Loan Manager page at `/manager/` (see the [demo guide](investor-demo.md)).
One loan manager identity holds the reviewer, supervisor and auditor roles; its actions call
the same audited review, recourse and monitoring code through `/api/v1/manager/*`, and case
claiming happens automatically. The API enforces roles independently of the UI, and the page
never opens the audit database directly. **Ask borrower** records a `REQUEST_INFORMATION`
event and shows the message on the borrower page; the borrower's update is re-evaluated as a
`REEVALUATE` event (reason `BORROWER_UPDATE`) and returns to the manager for a decision.

## Validation

Run `python -m pytest tests/ -q`. Offline tests cover role denial, tenant isolation,
assignment and version conflicts, acceptance/override provenance, required-check
approval restrictions, corrected-evidence re-evaluation, supervisor takeover, action
replays, durable evaluation idempotency, lease fencing and transaction rollback/retry.
Live PostgreSQL deployment, SSO integration and external loan-origination callbacks
are not exercised by these SQLite-based tests. No disbursement or outbound notification
is performed by review actions.

## Cash-flow evidence and consent

The Loan Manager page displays aggregate cash-flow evidence, monthly income, recurring debts,
living expenses, policy citations and all four stress results. It fetches the current
consent state separately from the immutable assessment. Integrators register signed
provider consent receipts and statements through the [cash-flow API](cashflow-assessment.md).
Reviewers/supervisors can inspect and revoke tenant-owned consents; auditors only inspect.
For corrected evidence, claim the case and re-evaluate with borrower_subject_id,
cashflow_evidence_id and essential_monthly_expenses_inr in the application JSON.
Record the receipt/statement references and a justification. Approval cannot bypass
failed cash-flow checks; obtain corrected evidence and a fresh assessment first.
Revoked/expired consent, stale statements and changed lender limits block approval.
New decisions and re-evaluations fence consent validity in their audit transaction.
Revocation preserves historical decisions and their evidence versions.

## Monitoring interventions

Monitoring holds append a `MONITORING_HOLD` event and a new current review snapshot
to affected unresolved cases, retaining the original decision/audit. A subgroup
disparity pauses the whole model/product cohort. Case versions advance; reload
before acting. Alert resolution requires a sufficiently supported clean report and
supervisor justification. Held cases then require re-evaluation; resolution alone
does not approve them; the Loan Manager page's **Resume** re-checks held cases after resolution.
See [monitoring controls](model-monitoring.md) and the [demo guide](investor-demo.md).
