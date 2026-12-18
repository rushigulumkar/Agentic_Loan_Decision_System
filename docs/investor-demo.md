# Loan Intelligence demo

Two pages, no bank credentials, cloud services, Node dependencies or production database:

- **Borrower page** — `/apply/`: apply for a loan or check an application with its ID and PIN.
- **Loan Manager page** — `/manager/`: live dashboard, every application, decisions and model health.

From `Agentic_Loan_Decision_System`, run:

```powershell
python -m demo.run --port 8765
```

Open **http://127.0.0.1:8765/apply/** and **http://127.0.0.1:8765/manager/**. Keep the
terminal running; Ctrl+C stops it. Windows users can also run `./Start-InvestorDemo.ps1 -Port 8765`
(add `-Background` for a hidden worker; its process ID and logs are written to
`data/investor-demo-8765.process.json`). The launcher never terminates an existing process
to take its port. Each launch creates a fresh isolated session database and policy
snapshot under `data/investor-demo/<session-id>/`. The old `/console/` URL redirects to `/manager/`.

The terminal prints 24 seeded borrower logins (application ID + PIN): the four original
walkthrough cases and [20 additional scenarios](demo-applications.md). They are also
returned by `GET /demo/session` as `seeded_applicants`.

On the borrower home page, **Explore the demo** opens any seeded application's status
without copying IDs or PINs. On the manager page, **Find an application** searches names,
IDs and reasons (for example, `Demo 10` or `Income`). These fixtures are recreated on
every demo restart through the real borrower APIs; outcomes are never hardcoded.

| Seeded applicant | Outcome | Shows |
| --- | --- | --- |
| Aarav Mehta | Auto-approved | All checks pass, default risk under the limit |
| Diya Rao | Needs review (affordability) | **Offer new terms** finds verified smaller amount / longer tenure options |
| Kabir Shah | Auto-rejected | Default risk above the limit |
| Meera Iyer | Needs review (bank evidence missing) | **Ask borrower** → borrower connects bank → re-check → approve |

## The borrower page

1. **About you** — name, age, gender, PIN code, occupation, PAN or Aadhaar, politically exposed person.
2. **Money** — monthly income, existing EMIs, living expenses.
3. **Loan** — amount and tenure; EMI and the Key Fact Statement (rate, APR, fee, amount received, total cost) update live. Accepting the KFS is required.
4. **Bank** — consent + **Connect bank** (Account Aggregator style). In the demo this creates
   signed synthetic statements that mirror the declared figures.

Submitting shows an **application ID and PIN**. The status screen shows Submitted → Checking →
Decision and one of: Approved, Not approved (with the reason), Under review, More information
needed (the manager's message plus an update form), or a New offer (accept/decline).

In the demo the credit score and KYC result come from `demo/identity.py`: the same ID number
always gets the same synthetic score (620 to 850, the model's training range). Real deployments must plug in bureau, KYC and
Account Aggregator providers; until they do, applications go to manual review and **Connect
bank** reports that bank connection isn't set up. Evidence is never invented.

## The Loan Manager page

- **Tiles**: Applied, In process (waiting on the borrower), Auto-approved, Auto-rejected, Needs
  review, You approved, You rejected. Click a tile to filter.
- **Why rejected / Why in review**: counts by reason.
- **Applications**: tabs All · Needs review · Auto-approved · Rejected · Waiting on borrower.
  The page refreshes every 5 seconds.
- **Application drawer**: key numbers, every check (✓ / ✕ / not reached), timeline and applicant
  details. For cases that need a decision: **Approve**, **Reject** (reason + optional note),
  **Ask borrower** and **Offer new terms**. Auto-decided cases are view-only. Approval is refused
  while required checks are failing — ask the borrower or send an offer instead.
- **Model health**: the top badge shows *Automation running* or *Automation paused*. When paused,
  a banner lists what drifted and how many applications are held; **Resume** records what was
  checked and a reference, resolves the alerts (only if a clean report exists) and re-checks
  the held applications. The demo adds **Simulate drift** and **Simulate recovery**.
- **Demo monitoring settings**: the model's reference is the 2020 validation period, limited to
  applicants who pass the lending rules and stress tests (the same population the model scores),
  and the synthetic training data is priced at the product's fixed rate. Drift is measured over
  the latest 200 applications and needs at least 150 scored ones. With the earlier 80-application
  window, unchanged data raised a false drift alarm about 30% of the time; now it is under 0.5%,
  while the simulated drift is still detected clearly.

One Loan Manager identity holds the reviewer, supervisor and auditor roles; the backend's case
claiming happens automatically. Multi-manager queues are intentionally out of scope for now.

## A five-minute walkthrough

1. **Manager page** — four seeded applicants, the tiles and the two reason charts.
2. **Borrower page → Apply** — fill the four steps with fictional details and connect the bank.
   Submit, note the ID and PIN, and see the result. The manager dashboard updates within 5 seconds.
3. **Meera Iyer** — open her case, **Ask borrower** to connect her bank. On the borrower page,
   check her status with her ID and PIN, connect the bank and send the update. Back on the
   manager page she now shows *Recommended for approval*; approve her.
4. **Diya Rao** — **Offer new terms**, pick an option and send it. Accept it on the borrower page;
   the application is re-checked and comes back to you to approve.
5. **Simulate drift** — automation pauses and affected applications are held. **Simulate
   recovery**, then **Resume** with a note and reference; held applications are re-checked.

All borrowers, statements, consent receipts, policies, scores and portfolio samples are
manufactured. The score comes from a fitted logistic-regression model with separately fitted
sigmoid calibration, trained on 8,000 simulated default outcomes, and is **not** validated on
real repayment data. Records carry `data_mode=SYNTHETIC_DEMO` and both pages label the mode.
No regulatory approval, RBI certification, real financial performance or production readiness
is asserted.

The runner disables `.env` loading, removes external database/provider credentials, creates
fresh local signing/bearer secrets and binds only to loopback. Keep it local: the manager page
receives an automatic synthetic session credential. No external fonts, images or CDN scripts
are used.

## Real API mode

Run the normal API (`uvicorn api.app:app`) and open `/apply/` and `/manager/`. Demo routes are
absent. Set `APPLICANT_TENANT_ID` to open the borrower page for one lender tenant (unset = the
page shows that applications are closed). The manager page asks for an access key: a bearer
credential from `LOAN_API_IDENTITIES` holding at least the `supervisor` role (give the loan
manager `reviewer`, `supervisor` and `auditor`). The key stays in page memory only.
Bureau, KYC and Account Aggregator adapters are plugged in through `api.portal.Connectors`
on `app.state.applicant_connectors`. Borrower PINs are stored as salted PBKDF2 hashes and only
the last four ID digits are kept.

## Reproducible end-to-end check

With a fresh demo running, execute:

```powershell
python -m demo.smoke --url http://127.0.0.1:8765
```

This script refuses non-loopback/non-demo targets. It exercises all four scenarios,
idempotent replays, human review, verified recourse, drift holds, evidenced recovery,
re-evaluation and a borrower → loan manager round trip (apply, ask, update, approve) using
the real APIs. It changes synthetic session data, so restart
the demo afterward for a clean investor presentation. Automated unit/API tests are
in `tests/test_pd_serving.py`, `tests/test_monitoring.py` and `tests/test_portal.py`,
with training checks in `tests/test_real_training.py`.


## Applicant scenario matrix

```powershell
python -m demo.scenarios --url http://127.0.0.1:8765
```

Sends 32 applicant profiles (credit bands, affordability, income levels, missing or
mismatched bank evidence, PAN/Aadhaar, PEP, occupation, age, gender and combined cases)
through the borrower page API and writes [scenario-results.md](scenario-results.md) and a
JSON copy. For every applicant it records the actual outcome, the check that stopped
automation and the applicant's own outcome with any cohort-wide drift hold set aside. Run it
on a fresh demo; it changes session data.

## Hosted investor demo on Render

The hosted runner defaults to **API-only** (`SERVE_FRONTEND=false`). Its `/apply/`,
`/manager/`, `/console/`, and frontend asset paths return 404. Deploy the browser
pages to Vercel using [frontend/README.md](../frontend/README.md); Vercel proxies
API and synthetic demo requests to Render. The local `demo.run` instructions
above still serve both pages for local development. The hosted dependency lock
uses `xgboost-cpu` to avoid downloading unused CUDA packages; training provenance
records the actual installed distribution in its reproducible environment lock.

`render.yaml` defines a separate **loan-intelligence-demo** Python web service from
branch **Main**, with the API on Render and the pages on Vercel. Build with
`pip install -r requirements-demo.txt` and start with `python -m demo.hosted`.
`LOAN_HOSTED_DEMO=true` explicitly opts into a public synthetic demo. Render supplies
`RENDER_EXTERNAL_HOSTNAME` and `PORT`; the server trusts that exact hostname, binds
on `0.0.0.0`, and runs one worker. Do not run the local-only launcher on Render.
The Blueprint requests deployment after CI checks pass; manually created services
must use the matching branch/build/start settings in their Render configuration.

The hosted demo generates isolated synthetic credentials, statements, policies,
default outcomes and a fresh SQLite session at startup. It discards external
bank/cloud credentials and never loads `.env`. The normal `api.app:app` entry point
has no demo routes. No bank connection or production borrower data is needed.

This is a **public shared demonstration**, with synthetic supervisor capabilities
available to visitors. Use fictional information only. Changes made by one visitor
are visible to others, including drift holds and review actions. Sessions and their
exports are disposable; they reset on a deploy/restart. There is no persistent-disk
or paid-service requirement in this configuration. A free instance can sleep when
idle, so open the page before presenting and allow startup to finish.

For an explicitly authorized hosted check:

```powershell
python -m demo.smoke --url https://YOUR-OBSERVED-SERVICE.onrender.com --allow-hosted-demo
```

The full live Vercel workflow can also be checked explicitly:

```powershell
python -m demo.smoke --url https://loan-intelligence-xi.vercel.app --allow-hosted-demo
```

This flag allows HTTPS Render subdomains and the exact Loan Intelligence Vercel
origin, and requires a hosted synthetic session. It rejects unrelated Vercel sites,
credentials in URLs, paths, query strings and arbitrary production endpoints.
The check changes synthetic data; redeploy without source changes afterward for a
clean presentation. No real scores, approval rates or investment returns are claimed.

The check verifies all 24 seeded applications, matching borrower/manager status,
quotes, direct approval, ask/update/approve, product-priced offers (accept/approve
and decline/reject), idempotency, recourse, drift routing, blocked premature resume,
and recovery through the manager API. Four Node regression checks exercise delayed
frontend responses, consumed bank links and drawer navigation. Portal offers display
fees and total cost, use product amount steps, and reject changed product pricing.

GitHub Actions now runs lending tests and a separate Linux job that starts the
exact pinned Render environment and executes the investor workflow. Deployments
use **Main**. An optional `RENDER_DEPLOY_HOOK_URL` repository secret can trigger a
deploy after both jobs pass; the secret is never committed. Render service details
and observed deployment status determine the real URL, not the requested name.
