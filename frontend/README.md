# Frontend

Two pages, plain HTML, CSS and JavaScript with no build step:

- `apply/` — borrower page, served at `/apply/`.
- `manager/` — Loan Manager page, served at `/manager/`.
- `shared/base.css` — shared styles, served at `/assets/base.css`.

The isolated synthetic demo (`python -m demo.run --port 8765`) serves both pages with
seeded applicants. See [the investor demo guide](../docs/investor-demo.md)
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
Vercel account connection and an actual successful deployment are still
required before a live Vercel URL can be provided. After deployment, check
both pages, shared styles, demo sign-in, a read-only dashboard load, and a
synthetic borrower submission before using the URL in a video. The external
proxy needs a live check to confirm Render's trusted-host behavior. The hosted
Render runner now defaults to `SERVE_FRONTEND=false`; page and static-asset
routes return 404 there while `/api/*`, `/demo/*`, and `/health` remain available.
Local `demo.run` and the normal API retain their pages unless this flag is disabled.

Configuration reference: [Vercel external rewrites](https://vercel.com/docs/routing/rewrites).
