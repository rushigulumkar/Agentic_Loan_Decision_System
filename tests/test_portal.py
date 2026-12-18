"""Borrower page and loan manager page APIs over the authoritative decision workflow."""
import math
import uuid
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from api import portal
from api.app import app
from api.auth import Principal, authenticated_principal
from api.routes import evaluate as route
from agents.decision_engine import review_response
from tests.pd_fixtures import automatic

TENANT = "test-tenant"
PERSON = {"full_name": "Test Borrower", "age_years": 34, "gender": "Female", "pin_code": "560001",
          "employment_type": "salaried", "id_type": "PAN", "id_number": "ABCDE1234F", "pep": False,
          "kfs_acknowledged": True, "monthly_income_inr": 100000, "existing_monthly_obligations_inr": 5000,
          "essential_monthly_expenses_inr": 25000, "requested_amount_inr": 300000, "tenure_months": 36}


@pytest.fixture
def client(monkeypatch):
    from serving import service as serving_service
    from utils import cashflow_store
    from monitoring import service as monitoring_service
    monkeypatch.setattr(serving_service, "fence_model", lambda *a, **k: None)
    monkeypatch.setattr(serving_service, "guard_response", lambda db, tenant, data, response: response)
    monkeypatch.setattr(cashflow_store, "fence_assessment", lambda *a, **k: None)
    monkeypatch.setattr(cashflow_store, "guard_response", lambda db, data, response: response)
    monkeypatch.setattr(monitoring_service, "fence_assessment", lambda *a, **k: None)
    monkeypatch.setattr(monitoring_service, "guard_response", lambda db, tenant, data, response: response)
    monkeypatch.setenv("APPLICANT_TENANT_ID", TENANT)
    app.state.applicant_connectors = None
    return TestClient(app)


def engine(monkeypatch, outcome):
    """outcome: callable(data) -> 'REVIEW' | 'APPROVED' | 'REJECTED'."""
    def evaluate(data):
        result = outcome(data)
        if result == "REVIEW":
            return review_response(data["application_id"], "MISSING_EVIDENCE", "Evidence needs review")
        return automatic(data, .9 if result == "APPROVED" else .1)
    fn = Mock(side_effect=evaluate)
    monkeypatch.setattr(route, "_get_orchestrator", lambda: type("O", (), {"evaluate_application": staticmethod(fn)})())
    return fn


def apply(client, **extra):
    response = client.post("/api/v1/applicant/applications", json={**PERSON, "request_key": uuid.uuid4().hex, **extra})
    assert response.status_code == 200, response.text
    return response.json()


# ── Unit ───────────────────────────────────────────────────────────────────

def test_quote_matches_engine_emi_and_apr_includes_fees():
    q = portal.quote(300000, 36)
    rate = 12 / 1200
    expected = 300000 * rate / -math.expm1(-36 * math.log1p(rate))
    assert q["monthly_emi_inr"] == pytest.approx(expected, abs=.01)
    assert q["apr_pct"] > q["interest_rate_annual_pct"]
    assert q["net_disbursed_inr"] == 300000 - q["processing_fee_inr"]
    with pytest.raises(ValueError):
        portal.quote(10, 36)
    with pytest.raises(ValueError):
        portal.quote(300000, 7)


def test_pin_is_salted_and_verified():
    pin = portal.new_pin()
    stored = portal.hash_pin(pin)
    assert len(pin) == 6 and pin not in stored and stored != portal.hash_pin(pin)
    assert portal.check_pin(pin, stored) and not portal.check_pin("000000" if pin != "000000" else "111111", stored)
    assert not portal.check_pin(pin, "corrupt")


# ── Borrower page ──────────────────────────────────────────────────────────

def test_portal_closed_without_tenant(client, monkeypatch):
    monkeypatch.delenv("APPLICANT_TENANT_ID")
    assert client.get("/api/v1/applicant/product").status_code == 503
    assert client.post("/api/v1/applicant/applications", json={**PERSON, "request_key": uuid.uuid4().hex}).status_code == 503


def test_invalid_identity_and_missing_kfs_are_rejected(client, monkeypatch):
    engine(monkeypatch, lambda d: "REVIEW")
    bad = client.post("/api/v1/applicant/applications", json={**PERSON, "request_key": uuid.uuid4().hex, "id_number": "12345"})
    assert bad.status_code == 422
    no_kfs = client.post("/api/v1/applicant/applications", json={**PERSON, "request_key": uuid.uuid4().hex, "kfs_acknowledged": False})
    assert no_kfs.status_code == 422


def test_without_providers_application_goes_to_review_and_bank_is_unavailable(client, monkeypatch):
    fn = engine(monkeypatch, lambda d: "REVIEW")
    assert client.post("/api/v1/applicant/bank-link", json={"monthly_income_inr": 1, "existing_monthly_obligations_inr": 0,
                       "essential_monthly_expenses_inr": 0, "consent": True}).status_code == 503
    body = apply(client)
    sent = fn.call_args[0][0]
    # No bureau/KYC provider: evidence is left missing, never fabricated.
    assert "bureau_score" not in sent and "ovd_provided" not in sent and "cashflow_evidence_id" not in sent
    assert sent["kfs_provided"] is True and sent["employment_type"] == "salaried" and sent["apr_pct"] > 12
    assert body["status"]["status"] == "IN_REVIEW" and len(body["pin"]) == 6
    wrong = client.post("/api/v1/applicant/status", json={"application_id": body["application_id"], "pin": "999999" if body["pin"] != "999999" else "111111"})
    assert wrong.status_code == 404


def test_duplicate_submission_is_refused(client, monkeypatch):
    engine(monkeypatch, lambda d: "APPROVED")
    key = uuid.uuid4().hex
    first = client.post("/api/v1/applicant/applications", json={**PERSON, "request_key": key})
    assert first.status_code == 200
    assert client.post("/api/v1/applicant/applications", json={**PERSON, "request_key": key}).status_code == 409


def test_stale_offer_pricing_cannot_be_accepted(client, monkeypatch):
    from utils.db_utils import SessionLocal
    from utils.review_models import ApplicantFile
    evaluator=engine(monkeypatch,lambda data:"REVIEW")
    created=apply(client)
    with SessionLocal() as db:
        file=db.get(ApplicantFile,created["application_id"])
        file.offer={"status":"PENDING","product_sha256":"outdated-product"}
        db.commit()
    result=client.post(f"/api/v1/applicant/applications/{created['application_id']}/offer",json={
        "pin":created["pin"],"request_id":uuid.uuid4().hex,"accept":True})
    assert result.status_code==409 and "pricing" in result.json()["detail"]
    assert evaluator.call_count==1


# ── Loan manager page ──────────────────────────────────────────────────────

def test_ask_update_and_approve_round_trip(client, monkeypatch):
    calls = {"n": 0}

    def outcome(data):
        calls["n"] += 1
        return "REVIEW" if calls["n"] == 1 else "APPROVED"
    engine(monkeypatch, outcome)
    body = apply(client)
    identifier, pin = body["application_id"], body["pin"]

    detail = client.get(f"/api/v1/manager/applications/{identifier}").json()
    assert detail["stage"] == "needs_review" and detail["can_decide"] and detail["can_contact"]
    assert [c["label"] for c in detail["checks"]][0] == "Application details"

    asked = client.post(f"/api/v1/manager/applications/{identifier}/ask", json={"message": "Please send updated income details."})
    assert asked.status_code == 200 and asked.json()["stage"] == "waiting"
    view = client.post("/api/v1/applicant/status", json={"application_id": identifier, "pin": pin}).json()
    assert view["status"] == "INFO_NEEDED" and view["message"] == "Please send updated income details."

    updated = client.post(f"/api/v1/applicant/applications/{identifier}/update", json={
        "pin": pin, "request_id": uuid.uuid4().hex, "monthly_income_inr": 120000, "existing_monthly_obligations_inr": 5000,
        "essential_monthly_expenses_inr": 25000, "requested_amount_inr": 300000, "tenure_months": 36, "employment_type": "salaried"})
    assert updated.status_code == 200 and updated.json()["status"] == "IN_REVIEW"
    detail = client.get(f"/api/v1/manager/applications/{identifier}").json()
    assert detail["reason"] == "Recommended for approval" and detail["numbers"]["monthly_income_inr"] == 120000

    decided = client.post(f"/api/v1/manager/applications/{identifier}/decision",
                          json={"decision": "APPROVED", "reason": "VERIFIED_AFTER_REVIEW", "note": "Income verified."})
    assert decided.status_code == 200 and decided.json()["stage"] == "manager_approved"
    labels = [t["label"] for t in decided.json()["timeline"]]
    assert "Asked borrower for information" in labels and "Manager: approved" in labels
    assert client.post("/api/v1/applicant/status", json={"application_id": identifier, "pin": pin}).json()["status"] == "APPROVED"
    again = client.post(f"/api/v1/manager/applications/{identifier}/decision", json={"decision": "REJECTED", "reason": "OTHER"})
    assert again.status_code == 409


def test_manager_cannot_approve_failed_checks_but_can_reject_with_reason(client, monkeypatch):
    engine(monkeypatch, lambda d: "REVIEW")
    identifier = apply(client)["application_id"]
    approve = client.post(f"/api/v1/manager/applications/{identifier}/decision", json={"decision": "APPROVED", "reason": "OTHER"})
    assert approve.status_code == 409 and approve.json()["detail"].startswith("Can't approve")
    unknown = client.post(f"/api/v1/manager/applications/{identifier}/decision", json={"decision": "REJECTED", "reason": "MADE_UP"})
    assert unknown.status_code == 422
    reject = client.post(f"/api/v1/manager/applications/{identifier}/decision", json={"decision": "REJECTED", "reason": "LOW_AFFORDABILITY"})
    assert reject.status_code == 200 and reject.json()["stage"] == "manager_rejected" and reject.json()["reason"] == "Can't afford the EMI"


def test_dashboard_counts_and_reasons(client, monkeypatch):
    engine(monkeypatch, lambda d: {300000: "APPROVED", 400000: "REJECTED"}.get(d["requested_amount_inr"], "REVIEW"))
    before = client.get("/api/v1/manager/dashboard").json()["counts"]
    apply(client, requested_amount_inr=300000)
    apply(client, requested_amount_inr=400000)
    apply(client, requested_amount_inr=500000)
    dash = client.get("/api/v1/manager/dashboard").json()
    counts = dash["counts"]
    assert counts["applied"] - before["applied"] == 3
    assert counts["auto_approved"] - before["auto_approved"] == 1
    assert counts["auto_rejected"] - before["auto_rejected"] == 1
    assert counts["needs_review"] - before["needs_review"] == 1
    assert counts["applied"] == sum(counts[k] for k in ("in_process", "auto_approved", "auto_rejected", "needs_review",
                                                        "manager_approved", "manager_rejected"))
    assert any(r["label"] == portal.AUTO_REJECTION_LABEL for r in dash["rejection_reasons"])
    assert dash["model_health"]["status"] in ("RUNNING", "NOT_CONFIGURED", "PAUSED")
    assert {"APPROVED", "REJECTED"} == set(dash["reasons"])


def test_manager_pages_require_the_manager_role(client):
    app.dependency_overrides[authenticated_principal] = lambda: Principal("reviewer-only", TENANT, ("reviewer",))
    try:
        assert client.get("/api/v1/manager/dashboard").status_code == 403
    finally:
        app.dependency_overrides.pop(authenticated_principal, None)


def test_pages_are_served_and_old_console_redirects(client):
    assert "Apply for a loan" in client.get("/apply/").text
    assert "Loan Manager" in client.get("/manager/").text
    asset = client.get("/assets/base.css")
    assert asset.status_code == 200 and asset.headers["cache-control"] == "no-cache"
    moved = client.get("/console/", follow_redirects=False)
    assert moved.status_code == 308 and moved.headers["location"] == "/manager/"


def _case(record, data=None):
    from types import SimpleNamespace
    return SimpleNamespace(current_response={"decision_record": record}, application_data=data or {})


def _record(check, codes=(), cash=None, findings=()):
    return {"decision": "REVIEW_REQUIRED", "reason_codes": list(codes), "checks": [check],
            "cashflow_assessment": cash, "monitoring_assessment": {"findings": list(findings)}}


def test_guidance_names_the_mismatched_figures_and_drafts_the_borrower_message():
    check = {"name": "cashflow_verification", "status": "FAILED", "code": "CASHFLOW_REVIEW_REQUIRED", "message": "x"}
    record = _record(check, ["CASHFLOW_REVIEW_REQUIRED"], {"reason_codes": ["INCOME_MISMATCH"], "monthly_income_inr": 80000})
    case = _case(record, {"monthly_income_inr": 100000})
    assert portal.review_reason(record) == "Income doesn't match bank"
    g = portal.guidance(case)
    assert g["needed"] == ["Declared income ₹1,00,000 / month, bank shows ₹80,000"]
    assert "₹80,000" in g["ask"] and "₹1,00,000" in g["ask"]
    missing = _record(check, ["CASHFLOW_EVIDENCE_UNAVAILABLE"])
    assert portal.review_reason(missing) == "Bank evidence missing"
    assert "connect your bank" in portal.guidance(_case(missing))["ask"]


def test_guidance_says_when_nothing_from_the_borrower_helps():
    low = _record({"name": "hard_policy", "status": "FAILED", "code": "POLICY_REVIEW_REQUIRED",
                   "message": "Bureau score 690.0 is below minimum required 720 for personal loans"})
    assert portal.review_reason(low) == "Credit score below minimum"
    assert portal.guidance(_case(low))["ask"] is None
    monitor = {"name": "model_monitoring", "status": "FAILED", "code": "MONITORING_REVIEW_REQUIRED", "message": "x"}
    out = _record(monitor, findings=[{"code": "MONITORING_OUT_OF_REFERENCE", "metric": "requested_amount_inr", "value": 800000}])
    assert portal.review_reason(out) == "Outside model's tested range" and not portal.is_drift_hold(out)
    assert portal.guidance(_case(out))["needed"] == ["Loan amount ₹8,00,000 is outside the range the model was tested on"]
    held = _record(monitor, findings=[{"code": "MONITORING_ACTIVE_ALERT", "metric": "cohort", "value": None}])
    assert portal.review_reason(held) == "Held by model check" and portal.is_drift_hold(held)


def test_hold_raised_in_the_same_request_is_recognised_as_a_drift_hold():
    monitor = {"name": "model_monitoring", "status": "FAILED", "code": "MONITORING_REVIEW_REQUIRED", "message": "x"}
    record = _record(monitor, findings=[{"code": "DATA_DRIFT", "metric": "bureau_score", "value": None}])
    record["monitoring_assessment"]["active_alert_ids"] = ["alert-1"]
    assert portal.is_drift_hold(record) and portal.review_reason(record) == "Held by model check"
