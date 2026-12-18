# Loan Intelligence investor demo

The responsive web console provides an interactive lending demonstration without
bank credentials, cloud services, Node dependencies or a production database.

From `Agentic_Loan_Decision_System`, run:

```powershell
python -m demo.run --port 8765
```

Open **http://127.0.0.1:8765/console/**. Keep the terminal running. Ctrl+C stops it.
Windows users can also run `./Start-InvestorDemo.ps1 -Port 8765`. If the port is
already occupied, choose another port and use that port in the URL. Each launch
creates a fresh isolated session database and policy snapshot under
`data/investor-demo/<session-id>/`. Existing sessions are retained, not overwritten.
Use an ordinary local terminal if an agent sandbox isolates localhost networking.

For a hidden background server on Windows:

```powershell
./Start-InvestorDemo.ps1 -Port 8765 -Background
```

The launcher records its process ID in `data/investor-demo-8765.process.json` and
stdout/stderr logs beside it. It does not open a visible terminal window. To stop
it later, use Task Manager for the recorded Python process or `Stop-Process -Id`
with that still-running demo process ID. Choose a free port; the launcher never
terminates an existing process to take its port.

The browser title and product name are **Loan Intelligence**. The forest-green
sidebar and light workspace adapt to desktop/tablet/mobile widths. The console has:

- Overview metrics, session activity, recent applications and model/control health.
- Editable loan applications, live EMI/disposable-income estimates and four
  repeatable synthetic scenarios.
- An application detail view with every decision check, cash-flow stresses, cited
  sources, monitoring provenance and borrower explanations.
- A review queue with claim, information request, justified accept/override,
  corrected-evidence re-evaluation, release and supervisor takeover.
- Verified amount/tenure recourse, conditional costs and remaining requirements.
- Feature/prediction drift, subgroup rates/denominators, latched alerts, resolution
  forms and full reference/report provenance.
- Decision JSON, technical memo and workspace snapshot downloads.

## A five-minute walkthrough

1. **Overview.** Three seeded applications demonstrate an approval, cash-flow review
   and model-threshold rejection. These are actual calls through signed evidence
   import and the authoritative decision/audit API. Explain that session application
   metrics are separate from the manufactured historical monitoring cohort.
2. **New application → Healthy application.** Change principal or tenure and watch
   form estimates update. Evaluate and inspect the committed decision, evidence,
   four affordability scenarios and borrower explanation. Download its memo.
3. **Cash-flow shortfall / Missing evidence.** Demonstrate why a strong credit score
   alone is insufficient. Missing evidence or affordability concerns create manual
   review, not a fabricated model outcome. The model-caution preset demonstrates a
   threshold rejection after all mandatory checks pass.
4. **Review queue.** Open a case, claim it, record a justification and evidence
   reference. Request information or re-evaluate corrected evidence. Accept only
   after the mandatory checks pass. Claim first before re-evaluation; keep the
   borrower subject ID bound to the same case.
5. **Model monitoring → Simulate a shifted cohort.** A manufactured replay creates
   drift/prediction alerts. Inspect the model/product hold and new review events;
   new applicants in the affected cohort receive review regardless of subgroup.
6. **Replay a recovery cohort.** A new clean monitoring window does not erase
   history or dismiss alerts. Resolve each alert using its latest clean report,
   a meaningful investigation justification and a synthetic remediation reference.
   Re-evaluate held cases before approving; do not imply that resolution grants loans.

All demo users, borrower names, provider statements, consent receipts, source
citations and portfolio samples are manufactured. The score comes from an actually fitted logistic-regression model with separately
fitted sigmoid calibration, trained through the time-split pipeline on 8,000
simulated default outcomes. The untouched later synthetic test must pass configured
constraints before packaging. The demo approves only when PD is at or below its
validation-selected limit and all mandatory checks pass. This is **not** validation
on real credit or repayment outcomes. The deterministic soft-policy adapter remains
a fixture. Each launch retains its input, reports and packaged release in the
session directory. Startup includes training and validation.
Records carry `data_mode=SYNTHETIC_DEMO`; the UI labels this mode prominently.
No regulatory approval, RBI certification, real financial performance, production
readiness or investment return is asserted by these examples.

The runner disables `.env` loading, removes external database/provider credentials,
creates fresh local signing/bearer secrets, and binds only to loopback. It never
imports demo routes into the production API. Keep it local: it provides an automatic
synthetic session credential and is not a public authentication service. The
`/demo/prepare` endpoint signs local manufactured receipts/statements server-side;
signing secrets never reach the browser. Historical replay samples are explicitly
labelled synthetic and separate from live API applications. No external fonts,
images or CDN scripts are needed by the console.

## Connect the real API

Run the normal API and open `/console/`. Demo sessions/routes are absent. Use
**Workspace settings** to enter an API URL and an authorized bearer credential.
Credentials stay in tab memory, never localStorage. The normal API's CORS/host
configuration must permit the console origin for a remote connection. Use HTTPS
for remote APIs. Queue inspection needs reviewer/supervisor/auditor permissions;
application submission also needs integrator permission. Separate operator and
service identities in a real deployment.

Normal mode requires actual imported borrower/statement evidence and explicit
KYC/KFS/PEP assertions. It never creates synthetic bank data or defaults those
assertions for real applications. Configure reviewed policy/cash-flow/monitoring
bindings, model references and the trusted provider bridge as described in the
other guides. The UI displays a bounded set of loaded cases; portfolio totals and
loaded-page approval/capital figures are labelled accordingly. This is an operator
console, not a borrower consent portal or identity-provisioning system.

## Reproducible end-to-end check

With a fresh demo running, execute:

```powershell
python -m demo.smoke --url http://127.0.0.1:8765
```

This script refuses non-loopback/non-demo targets. It exercises all four scenarios,
idempotent replays, human review, verified recourse, drift holds, evidenced recovery
and re-evaluation using the real APIs. It changes synthetic session data, so restart
the demo afterward for a clean investor presentation. Automated unit/API tests are
in `tests/test_pd_serving.py` and `tests/test_monitoring.py`, with training checks
in `tests/test_real_training.py`.


## Hosted investor demo on Render

`render.yaml` defines a separate **loan-intelligence-demo** Python web service from
branch **Main**, with the frontend at `/console/`. Build with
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

This flag allows only HTTPS Render subdomains whose session identifies itself as
hosted and synthetic. It never enables testing arbitrary production endpoints.
The check changes synthetic data; redeploy without source changes afterward for a
clean presentation. No real scores, approval rates or investment returns are claimed.

GitHub Actions now runs lending tests and a separate Linux job that starts the
exact pinned Render environment and executes the investor workflow. Deployments
use **Main**. An optional `RENDER_DEPLOY_HOOK_URL` repository secret can trigger a
deploy after both jobs pass; the secret is never committed. Render service details
and observed deployment status determine the real URL, not the requested name.
