"""Run a matrix of applicant scenarios through the real pipeline of a local synthetic demo.

python -m demo.scenarios --url http://127.0.0.1:8765 --out docs/scenario-results.md

Every scenario goes through the borrower page API (bank link + application), exactly
as a borrower would. The report shows, for each applicant, the actual outcome, the
check that stopped automation, and the applicant's own outcome with any cohort-wide
drift hold set aside. Only a loopback synthetic demo is accepted.
"""
import argparse
import json
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from api.portal import CHECK_LABELS, check_group, drift_held, out_of_range_features, specific_reason
from demo.identity import demo_aadhaar, demo_pan

BASE = {"full_name": "Scenario Applicant", "age_years": 35, "gender": "Male", "pin_code": "400001",
        "employment_type": "salaried", "id_type": "PAN", "pep": False, "kfs_acknowledged": True,
        "monthly_income_inr": 100000, "existing_monthly_obligations_inr": 8000,
        "essential_monthly_expenses_inr": 25000, "requested_amount_inr": 300000, "tenure_months": 36}
GOOD = (780, 800)

# (id, group, name, overrides, credit score range, bank: "connect" | "none" | dict of bank figures)
SCENARIOS = [
    ("S01", "Credit", "Excellent credit score", {}, (810, 850), "connect"),
    ("S02", "Credit", "Good credit score", {}, (750, 770), "connect"),
    ("S03", "Credit", "At the policy minimum (720-724)", {}, (720, 724), "connect"),
    ("S04", "Credit", "Just below the minimum (705-719)", {}, (705, 719), "connect"),
    ("S05", "Credit", "Poor credit score (630-680)", {}, (630, 680), "connect"),
    ("S06", "Credit", "Minimum score, large short loan", {"requested_amount_inr": 600000, "tenure_months": 24}, (720, 724), "connect"),
    ("S07", "Affordability", "High existing EMIs (FOIR over 50%)", {"existing_monthly_obligations_inr": 45000}, GOOD, "connect"),
    ("S08", "Affordability", "High living expenses", {"essential_monthly_expenses_inr": 60000}, GOOD, "connect"),
    ("S09", "Affordability", "Tight but affordable budget", {"essential_monthly_expenses_inr": 50000}, GOOD, "connect"),
    ("S10", "Affordability", "Maximum amount over 12 months", {"requested_amount_inr": 800000, "tenure_months": 12}, GOOD, "connect"),
    ("S11", "Affordability", "Maximum amount over 60 months", {"requested_amount_inr": 800000, "tenure_months": 60}, GOOD, "connect"),
    ("S12", "Affordability", "Small loan, short tenure", {"requested_amount_inr": 50000, "tenure_months": 12}, GOOD, "connect"),
    ("S13", "Affordability", "No existing EMIs", {"existing_monthly_obligations_inr": 0}, GOOD, "connect"),
    ("S14", "Affordability", "Very low declared expenses", {"essential_monthly_expenses_inr": 5000}, GOOD, "connect"),
    ("S15", "Income", "Low income, small loan", {"monthly_income_inr": 35000, "existing_monthly_obligations_inr": 2000,
                                                 "essential_monthly_expenses_inr": 12000, "requested_amount_inr": 100000}, GOOD, "connect"),
    ("S16", "Income", "Lower-middle income", {"monthly_income_inr": 55000, "existing_monthly_obligations_inr": 4000,
                                              "essential_monthly_expenses_inr": 15000, "requested_amount_inr": 200000}, GOOD, "connect"),
    ("S17", "Income", "High income", {"monthly_income_inr": 300000, "essential_monthly_expenses_inr": 70000,
                                      "existing_monthly_obligations_inr": 20000}, GOOD, "connect"),
    ("S18", "Evidence", "No bank connected", {}, GOOD, "none"),
    ("S19", "Evidence", "Declared income above bank income", {}, GOOD,
     {"monthly_income_inr": 80000, "existing_monthly_obligations_inr": 8000, "essential_monthly_expenses_inr": 25000}),
    ("S20", "Evidence", "Hidden EMIs found in bank statements", {"existing_monthly_obligations_inr": 0}, GOOD,
     {"monthly_income_inr": 100000, "existing_monthly_obligations_inr": 15000, "essential_monthly_expenses_inr": 25000}),
    ("S21", "Identity", "Aadhaar instead of PAN", {"id_type": "AADHAAR"}, GOOD, "connect"),
    ("S22", "Identity", "Politically exposed person", {"pep": True}, GOOD, "connect"),
    ("S23", "Profile", "Self-employed", {"employment_type": "self_employed"}, GOOD, "connect"),
    ("S24", "Profile", "Business owner", {"employment_type": "business"}, GOOD, "connect"),
    ("S25", "Profile", "Age 21", {"age_years": 21}, GOOD, "connect"),
    ("S26", "Profile", "Age 58, 60-month loan", {"age_years": 58, "tenure_months": 60}, GOOD, "connect"),
    ("S27", "Profile", "Age 72", {"age_years": 72}, GOOD, "connect"),
    ("S28", "Profile", "Female applicant", {"gender": "Female"}, GOOD, "connect"),
    ("S29", "Profile", "Gender: Other", {"gender": "Other"}, GOOD, "connect"),
    ("S30", "Combined", "Strong earner, maximum amount", {"monthly_income_inr": 170000, "essential_monthly_expenses_inr": 35000,
                                                          "requested_amount_inr": 800000, "tenure_months": 48}, (800, 840), "connect"),
    ("S31", "Combined", "Weak on every count", {"existing_monthly_obligations_inr": 40000, "essential_monthly_expenses_inr": 45000},
     (630, 670), "none"),
    ("S32", "Combined", "Good credit, high expenses, long tenure", {"essential_monthly_expenses_inr": 55000, "tenure_months": 60}, GOOD, "connect"),
]

def classify(record):
    checks = record["checks"]
    failing = [c for c in checks if c["status"] != "PASS"]
    own = [c for c in failing if c["name"] != "model_monitoring"]
    findings = ((record.get("monitoring_assessment") or {}).get("findings") or [])
    codes = {f["code"] for f in findings}
    pd, limit = record.get("default_probability"), record.get("pd_threshold")

    def label(check):
        return f"{CHECK_LABELS.get(check_group(check['name']), check['name'])}: {specific_reason(record, check)}"

    if record["decision"] == "APPROVED":
        actual, why = "Auto-approved", "All checks passed, default risk under the limit"
    elif record["decision"] == "REJECTED":
        actual, why = "Auto-rejected", "Default risk above the limit"
    else:
        actual = "Manual review"
        if own:
            why = label(own[0])
        else:
            ranges = out_of_range_features(record)
            why = label(failing[0]) + (f" [{', '.join(ranges)}]" if ranges else "")
    # The applicant's own outcome, setting aside a cohort-wide drift hold.
    if own:
        underlying = "Manual review"
    elif codes & {"MONITORING_OUT_OF_REFERENCE", "MONITORING_UNAVAILABLE"}:
        underlying = "Manual review"  # the applicant's own data or setup, not the cohort alert
    elif pd is not None and limit is not None:
        underlying = "Auto-approved" if pd <= limit else "Auto-rejected"
    else:
        underlying = actual
    return actual, why, underlying, codes


def run(url):
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.scheme != "http":
        raise ValueError("Scenario runs change data: use a local synthetic demo only")
    rows = []
    with httpx.Client(base_url=url, timeout=120, trust_env=False) as client:
        session = client.get("/demo/session").json()
        if session.get("mode") != "SYNTHETIC_DEMO":
            raise ValueError("Refusing a non-demo workspace")
        auth = {"Authorization": "Bearer " + session["token"]}
        for sid, group, name, overrides, score, bank in SCENARIOS:
            body = {**BASE, **overrides, "full_name": f"{sid} {name}", "request_key": uuid.uuid4().hex}
            letters = "".join(chr(65 + int(d)) for d in sid[1:])
            body["id_number"] = demo_aadhaar(*score, int(sid[1:])) if body["id_type"] == "AADHAAR" else demo_pan(*score, "SC" + letters + "X")
            if bank != "none":
                figures = bank if isinstance(bank, dict) else {k: body[k] for k in ("monthly_income_inr",
                          "existing_monthly_obligations_inr", "essential_monthly_expenses_inr")}
                linked = client.post("/api/v1/applicant/bank-link", json={**figures, "consent": True})
                linked.raise_for_status()
                body["bank_link_id"] = linked.json()["link_id"]
            submitted = client.post("/api/v1/applicant/applications", json=body)
            if submitted.status_code != 200:
                rows.append({"id": sid, "group": group, "name": name, "actual": "Not accepted", "why": submitted.text[:120],
                             "underlying": "Not accepted", "codes": [], "score": None, "pd": None, "limit": None, "foir": None, "emi": None})
                continue
            application_id = submitted.json()["application_id"]
            case = client.get(f"/api/v1/review-cases/{application_id}", headers=auth).json()
            record = case["response"]["decision_record"]
            actual, why, underlying, codes = classify(record)
            metrics = record.get("financial_metrics") or {}
            rows.append({"id": sid, "group": group, "name": name, "application_id": application_id, "actual": actual,
                         "why": why, "underlying": underlying, "codes": sorted(codes),
                         "drift_held": drift_held(record),
                         "score": case["application_data"].get("bureau_score"), "pd": record.get("default_probability"),
                         "limit": record.get("pd_threshold"), "foir": metrics.get("foir_total_obligations_pct"),
                         "emi": metrics.get("proposed_emi_inr")})
    return rows


def markdown(rows, url):
    actual = Counter(r["actual"] for r in rows)
    underlying = Counter(r["underlying"] for r in rows)
    reasons = Counter(r["why"].split(" [")[0] for r in rows if r["actual"] == "Manual review")
    drift_from = next((r["id"] for r in rows if r.get("drift_held")), None)
    fmt = lambda v, p="": "N/A" if v is None else (f"{v * 100:.1f}%" if p == "%" else f"{v:,.0f}" if p == "n" else f"{v:.1f}%")
    out = [f"# Applicant scenario results",
           "",
           f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} by `python -m demo.scenarios` against a fresh "
           f"synthetic demo ({url}). {len(rows)} applicants went through the borrower page API (bank link, then application) "
           "and the full decision pipeline. Synthetic data only; this shows how the software routes applicants, not real credit performance.",
           "",
           "## Totals",
           "",
           "| Outcome | Actual | Applicant's own outcome (drift hold set aside) |",
           "| --- | ---: | ---: |"]
    for key in ("Auto-approved", "Auto-rejected", "Manual review", "Not accepted"):
        if actual[key] or underlying[key]:
            out.append(f"| {key} | {actual[key]} | {underlying[key]} |")
    out += ["", "## Why applications went to manual review", "", "| Reason | Count |", "| --- | ---: |"]
    out += [f"| {k} | {v} |" for k, v in reasons.most_common()]
    if drift_from:
        out += ["", f"A cohort drift alert opened during the run (first held: {drift_from}). From then on every new applicant was held "
                "for review regardless of their own data. The right-hand column above shows what each held applicant would have "
                "received on their own."]
    out += ["", "## Every scenario", "",
            "| # | Group | Scenario | Score | EMI | FOIR | Default risk / limit | Actual | Stopped by | Own outcome |",
            "| --- | --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |"]
    for r in rows:
        risk = "N/A" if r["pd"] is None else f"{r['pd'] * 100:.1f}% / {r['limit'] * 100:.1f}%"
        stop = "" if r["actual"] != "Manual review" else r["why"]
        out.append(f"| {r['id']} | {r['group']} | {r['name']} | {r['score'] or 'N/A'} | {fmt(r['emi'], 'n')} | {fmt(r['foir'])} | "
                   f"{risk} | {r['actual']} | {stop} | {r['underlying']} |")
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--out", default="docs/scenario-results.md")
    args = parser.parse_args()
    rows = run(args.url)
    Path(args.out).write_text(markdown(rows, args.url), encoding="utf-8")
    Path(args.out).with_suffix(".json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(markdown(rows, args.url))


if __name__ == "__main__":
    main()
