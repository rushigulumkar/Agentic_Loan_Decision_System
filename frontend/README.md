# Frontend

Two pages, plain HTML, CSS and JavaScript with no build step:

- `apply/` — borrower page, served at `/apply/`.
- `manager/` — Loan Manager page, served at `/manager/`.
- `shared/base.css` — shared styles, served at `/assets/base.css`.

The isolated synthetic demo (`python -m demo.run --port 8765`) serves both pages with
seeded applicants. See [the investor demo guide](../docs/investor-demo.md)
and [human review](../docs/human-review.md).
