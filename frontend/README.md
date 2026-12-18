# Frontend

Two pages, plain HTML, CSS and JavaScript:

- `apply/` — borrower page, served at `/apply/`.
- `manager/` — Loan Manager page, served at `/manager/`.
- `shared/base.css` — shared styles, served at `/assets/base.css`.

The isolated synthetic demo (`python -m demo.run --port 8765`) serves both pages with
24 seeded applicants (the original four plus [20 scenarios](../docs/demo-applications.md)).
The borrower home page has a sample-status picker and the manager list has name/ID/reason search.
See [the investor demo guide](../docs/investor-demo.md)
and [human review](../docs/human-review.md).

## Vercel frontend, Render API

Import this repository into Vercel with **Root Directory `frontend`**, framework
**Other**, and production branch **`Main`** (capital M). `vercel.json` selects
`node build.mjs` and output directory `dist`; no dependency install is needed.
Only the seven allowlisted browser files are copied to the output. No Python
API, model, environment file, or video artifact is included in that output.

The root URL opens `/manager/`; borrowers use `/apply/`. Legacy `/console/`
links redirect to the manager page. `/api/*`, `/demo/*`, and `/health` are
proxied to the existing synthetic Render demo at
`https://loan-intelligence-demo.onrender.com`. The browser keeps making
same-origin requests, and no manager key needs to be embedded in the bundle.
API and demo responses must remain uncached. This deployment is for synthetic
demonstrations, and shares the Render demo's state and restart behavior.

For a local build, run `node frontend/build.mjs` from the repository root.
After a deployment, check both pages, shared styles, demo sign-in, a read-only
dashboard load, and a synthetic borrower submission. The external proxy must
reach Render successfully without changing its trusted-host configuration. The hosted
Render runner now defaults to `SERVE_FRONTEND=false`; page and static-asset
routes return 404 there while `/api/*`, `/demo/*`, and `/health` remain available.
Local `demo.run` and the normal API retain their pages unless this flag is disabled.

### Connected Git deployment

The existing Vercel project **loan-intelligence** in **rishi's projects** is linked
to `rushigulumkar/Agentic_Loan_Decision_System`. Its production branch is **Main**,
so pushes to that branch automatically create production deployments. The root
directory is `frontend`, the Node version is 24, the build command is
`node build.mjs`, and the output directory is `dist`.

- [Loan Manager](https://loan-intelligence-xi.vercel.app/manager/)
- [Borrower application](https://loan-intelligence-xi.vercel.app/apply/)
- [Production branch settings](https://vercel.com/rishis-projects-742c9314/loan-intelligence/settings/environments/production)

Keep `frontend/vercel.json` with the frontend so Git deployments use the same
routes, proxy destinations, and cache controls as the initial direct deployment.
The API stays on Render; its frontend page routes are disabled. GitHub integration
does not require storing a Vercel token in this repository or adding a second
deployment workflow to GitHub Actions.

Configuration reference: [Vercel external rewrites](https://vercel.com/docs/routing/rewrites).
