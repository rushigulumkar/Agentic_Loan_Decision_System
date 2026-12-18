"""Loan manager page API: one dashboard call, case detail and the manager's actions.

A single loan manager identity holds reviewer, supervisor and auditor roles. Case
claiming is done automatically; every action still goes through the audited review,
recourse and monitoring code paths.
"""
import uuid
from collections import Counter
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from api import portal
from api.auth import Principal, require
from utils.db_utils import get_db
from utils.review_models import (ApplicantFile, MonitoringAlert, MonitoringDeployment, RecourseRun,
                                 ReviewCase, ReviewEvent)

router = APIRouter(prefix="/manager")
manager = require("supervisor")

ALERT_TITLES = {
    "DATA_DRIFT": "Applicant data has shifted",
    "PREDICTION_DRIFT": "Risk scores have shifted",
    "CATEGORY_DRIFT": "Occupation mix has shifted",
    "MISSINGNESS_DRIFT": "More data is missing",
    "OUT_OF_REFERENCE": "Values outside the trained range",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Decide(Strict):
    decision: Literal["APPROVED", "REJECTED"]
    reason: str
    note: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def known_reason(self):
        if self.reason not in portal.MANAGER_REASONS[self.decision]:
            raise ValueError("Choose a listed reason")
        return self


class Ask(Strict):
    message: str = Field(min_length=10, max_length=1000)


class SendOffer(Strict):
    run_id: str = Field(min_length=8, max_length=64)
    option: int = Field(ge=0, le=20)


class Resolve(Strict):
    note: str = Field(min_length=10, max_length=2000)
    reference: str = Field(min_length=2, max_length=512)


def files_for(db, tenant, ids):
    if not ids:
        return {}
    return {f.application_id: f for f in db.query(ApplicantFile).filter(
        ApplicantFile.tenant_id == tenant, ApplicantFile.application_id.in_(ids))}


def model_health(db, tenant, cases=()):
    dep = (db.query(MonitoringDeployment).filter_by(tenant_id=tenant)
           .order_by(MonitoringDeployment.activated_at.desc()).first())
    if dep is None:
        return {"status": "NOT_CONFIGURED", "alerts": [], "held": 0}
    alerts = db.query(MonitoringAlert).filter_by(tenant_id=tenant, deployment_id=dep.id, status="OPEN").all()
    held = 0
    for case in cases:
        if case.status in ("OPEN", "IN_REVIEW"):
            held += portal.is_drift_hold(portal.record_of(case))
    rows = []
    for alert in alerts:
        finding = alert.finding or {}
        code = alert.code.split(":")[0]
        title = ALERT_TITLES.get(code) or ("Approval gap between groups" if code.startswith("SUBGROUP_") else finding.get("message", code))
        rows.append({"alert_id": alert.id, "title": title, "metric": alert.metric,
                     "detail": finding.get("message", ""), "created_at": alert.created_at.isoformat() + "Z"})
    return {"status": "PAUSED" if alerts else "RUNNING", "alerts": rows, "held": held}


def get_case(db, tenant, application_id):
    case = db.query(ReviewCase).filter_by(application_id=application_id, tenant_id=tenant).first()
    if case is None:
        raise HTTPException(404, "Application not found")
    return case


def open_for_action(db, principal, application_id):
    case = get_case(db, principal.tenant_id, application_id)
    if case.status in ("AUTO_DECIDED", "RESOLVED"):
        raise HTTPException(409, "This application is already decided")
    if case.assignee != principal.user_id:
        from api.routes.reviews import Action, act
        act(application_id, Action(request_id=uuid.uuid4().hex, expected_version=case.version,
            action="TAKE_OVER" if case.assignee else "CLAIM", justification="Loan manager opened this application.",
            reason_codes=["MANAGER_REVIEW"]), principal, db)
        db.expire_all()
        case = get_case(db, principal.tenant_id, application_id)
    return case


def friendly(exc: HTTPException, case=None) -> HTTPException:
    text = str(exc.detail)
    if case is not None and exc.status_code == 409:
        text = portal.approval_block(text, case)
    return HTTPException(exc.status_code, text)


# ── Dashboard ──────────────────────────────────────────────────────────────

@router.get("/dashboard")
def dashboard(principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    cases = (db.query(ReviewCase).filter_by(tenant_id=principal.tenant_id)
             .order_by(ReviewCase.updated_at.desc()).all())
    files = files_for(db, principal.tenant_id, [c.application_id for c in cases])
    counts = Counter()
    rejections, reviews, rows = Counter(), Counter(), []
    for case in cases:
        file = files.get(case.application_id)
        current = portal.stage(case, file)
        counts[current] += 1
        record = portal.record_of(case)
        if current in ("auto_rejected", "manager_rejected"):
            reason = portal.rejection_reason(case)
            rejections[reason] += 1
        elif current == "needs_review":
            reason = portal.review_reason(record)
            reviews[reason] += 1
        elif current == "waiting":
            reason = "Offer sent" if (file and (file.offer or {}).get("status") == "PENDING") else "Asked for information"
        else:
            reason = "Approved"
        if len(rows) < 300:
            rows.append({"application_id": case.application_id, "name": portal.applicant_name(case, file),
                         "amount_inr": case.application_data.get("requested_amount_inr"),
                         "tenure_months": case.application_data.get("tenure_months"),
                         "stage": current, "reason": reason, "updated_at": case.updated_at.isoformat() + "Z"})
    return {
        "counts": {"applied": len(cases), "in_process": counts["waiting"], "auto_approved": counts["auto_approved"],
                   "auto_rejected": counts["auto_rejected"], "needs_review": counts["needs_review"],
                   "manager_approved": counts["manager_approved"], "manager_rejected": counts["manager_rejected"]},
        "rejection_reasons": [{"label": k, "count": v} for k, v in rejections.most_common()],
        "review_reasons": [{"label": k, "count": v} for k, v in reviews.most_common()],
        "model_health": model_health(db, principal.tenant_id, cases),
        "applications": rows,
        "reasons": {d: [{"code": c, "label": l} for c, l in r.items()] for d, r in portal.MANAGER_REASONS.items()},
    }


@router.get("/applications/{application_id}")
def detail(application_id: str, principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    case = get_case(db, principal.tenant_id, application_id)
    file = files_for(db, principal.tenant_id, [application_id]).get(application_id)
    events = (db.query(ReviewEvent).filter_by(tenant_id=principal.tenant_id, application_id=application_id)
              .order_by(ReviewEvent.timestamp).all())
    record = portal.record_of(case)
    data = case.application_data
    current = portal.stage(case, file)
    decided = case.status in ("AUTO_DECIDED", "RESOLVED")
    return {
        "application_id": application_id, "stage": current, "version": case.version,
        "platform_decision": case.original_response["decision_record"]["decision"],
        "decision": record["decision"],
        "reason": portal.rejection_reason(case) if current.endswith("rejected") else portal.review_reason(record),
        "applicant": {"name": portal.applicant_name(case, file), "age_years": data.get("age_years"),
                      "gender": data.get("gender"), "employment_type": data.get("employment_type"),
                      "pin_code": data.get("pin_code"), "pep": data.get("pep_flag"),
                      "id": f"{file.id_type} ••••{file.id_last4}" if file else data.get("ovd_type"),
                      "bureau_score": data.get("bureau_score")},
        "numbers": portal.money(case),
        "checks": portal.checks_view(record),
        "guidance": portal.guidance(case),
        "timeline": portal.timeline(case, events, file),
        "message": file.message if file else None,
        "offer": {k: v for k, v in (file.offer or {}).items() if k != "application"} if file and file.offer else None,
        "can_decide": not decided,
        "can_approve":not decided and record["decision"]=="APPROVED" and all(c["status"]=="PASS" for c in record.get("checks",[])),
        "can_contact": (not decided) and file is not None,
    }


# ── Actions ────────────────────────────────────────────────────────────────

@router.post("/applications/{application_id}/decision")
def decide(application_id: str, body: Decide, principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    from api.routes.reviews import Action, act
    case = open_for_action(db, principal, application_id)
    label = portal.MANAGER_REASONS[body.decision][body.reason]
    justification = f"Loan manager decision: {label}." + (f" {body.note}" if body.note else "")
    action = "ACCEPT" if portal.record_of(case)["decision"] == body.decision else "OVERRIDE"
    try:
        act(application_id, Action(request_id=uuid.uuid4().hex, expected_version=case.version, action=action,
            justification=justification, reason_codes=[body.reason], decision=body.decision if action == "OVERRIDE" else None),
            principal, db)
    except HTTPException as exc:
        raise friendly(exc, case)
    file = files_for(db, principal.tenant_id, [application_id]).get(application_id)
    if file and (file.offer or {}).get("status") == "PENDING":
        file.offer = {**file.offer, "status": "WITHDRAWN"}
        db.commit()
    return detail(application_id, principal, db)


@router.post("/applications/{application_id}/ask")
def ask(application_id: str, body: Ask, principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    from api.routes.reviews import Action, act
    file = files_for(db, principal.tenant_id, [application_id]).get(application_id)
    if file is None:
        raise HTTPException(409, "This applicant can't be contacted through the borrower page")
    case = open_for_action(db, principal, application_id)
    try:
        act(application_id, Action(request_id=uuid.uuid4().hex, expected_version=case.version, action="REQUEST_INFORMATION",
            justification=body.message, reason_codes=["MORE_INFORMATION"]), principal, db)
    except HTTPException as exc:
        raise friendly(exc)
    file.message, file.message_at = body.message, datetime.utcnow()
    db.commit()
    return detail(application_id, principal, db)


@router.post("/applications/{application_id}/offer-options")
async def offer_options(application_id: str, principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    from agents.recourse import RecourseRequest
    from api.routes.recourse import create_proposal
    if files_for(db, principal.tenant_id, [application_id]).get(application_id) is None:
        raise HTTPException(409, "This applicant can't be contacted through the borrower page")
    case = open_for_action(db, principal, application_id)
    amount = float(case.application_data.get("requested_amount_inr") or 0)
    report = await create_proposal(application_id, RecourseRequest(request_id=uuid.uuid4().hex, expected_version=case.version,
        minimum_net_disbursement_inr=max(1000.0, round(amount * .25, -3))), principal, db,
        borrower_product=portal.load_product())
    options = [{"option": i, "amount_inr": o["cost"]["principal_inr"], "tenure_months": o["cost"]["tenure_months"],
                "monthly_emi_inr": o["cost"]["monthly_emi_inr"],"cost":o["cost"],
                "conditions":o["remaining_conditions"]} for i, o in enumerate(report["options"])]
    return {"run_id": report["run_id"], "options": options,
            "note": None if options else "No smaller amount or longer tenure passes the checks."}


@router.post("/applications/{application_id}/offer")
def send_offer(application_id: str, body: SendOffer, principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    file = files_for(db, principal.tenant_id, [application_id]).get(application_id)
    if file is None:
        raise HTTPException(409, "This applicant can't be contacted through the borrower page")
    case = open_for_action(db, principal, application_id)
    run = db.query(RecourseRun).filter_by(id=body.run_id, tenant_id=principal.tenant_id, application_id=application_id).first()
    if run is None or body.option >= len(run.report["options"]):
        raise HTTPException(404, "Offer option not found")
    if run.base_version != case.version or run.base_application_data.get("borrower_subject_id") != case.application_data.get("borrower_subject_id"):
        raise HTTPException(409, "Application changed. Find options again.")
    chosen = run.report["options"][body.option]
    cost = chosen["cost"]
    from rules.policy_evidence import digest
    if run.report.get("borrower_product_sha256")!=digest(portal.load_product()):
        raise HTTPException(409,"Product pricing changed. Find options again.")
    file.offer = {"status": "PENDING", "run_id": run.id, "option": body.option, "sent_at": datetime.utcnow().isoformat() + "Z",
                  "amount_inr": cost["principal_inr"], "tenure_months": cost["tenure_months"],
                  "monthly_emi_inr": cost["monthly_emi_inr"], "interest_rate_annual_pct": cost["annual_rate_pct"],
                  "cost":cost,"conditions":chosen["remaining_conditions"],
                  "product_sha256":run.report["borrower_product_sha256"],
                  "application": chosen["scenario_application"]}
    db.commit()
    return detail(application_id, principal, db)


@router.post("/model-health/resolve")
async def resolve_model_health(body: Resolve, principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    from api.routes.monitoring import Run, Resolve as ResolveAlert, run, resolve
    dep = (db.query(MonitoringDeployment).filter_by(tenant_id=principal.tenant_id)
           .order_by(MonitoringDeployment.activated_at.desc()).first())
    if dep is None:
        raise HTTPException(404, "Model monitoring isn't set up")
    alerts = db.query(MonitoringAlert).filter_by(tenant_id=principal.tenant_id, deployment_id=dep.id, status="OPEN").all()
    if not alerts:
        return await recheck_held(db, principal)
    run(Run(request_id=uuid.uuid4().hex, justification="Loan manager re-checked model health before resuming.",
            evidence_refs=[body.reference], deployment_id=dep.id, expected_generation=dep.generation), principal, db)
    for alert in alerts:
        db.expire_all()
        dep = db.get(MonitoringDeployment, dep.id)
        try:
            resolve(alert.id, ResolveAlert(request_id=uuid.uuid4().hex, justification=body.note, evidence_refs=[body.reference],
                    deployment_id=dep.id, expected_generation=dep.generation, clean_report_id=dep.latest_report_id or ""),
                    principal, db)
        except HTTPException as exc:
            if exc.status_code == 409:
                raise HTTPException(409, "Drift is still present. Automation stays paused.")
            raise
    db.expire_all()
    return await recheck_held(db, principal)


async def recheck_held(db, principal):
    """Re-check applications held by a model-health alert so they are decided under the
    current controls instead of staying on a stale hold."""
    from api.routes.applicant import recheck
    held = [c for c in db.query(ReviewCase).filter(ReviewCase.tenant_id == principal.tenant_id,
            ReviewCase.status.in_(("OPEN", "IN_REVIEW"))).all()
            if portal.is_drift_hold(portal.record_of(c))]
    failed = 0
    for case in held:
        try:
            await recheck(db, case, dict(case.application_data), principal.tenant_id, uuid.uuid4().hex, "MONITORING_RESUMED",
                          "Automation resumed after the model health check; held application re-checked.",
                          principal=principal, release_automated=True)
        except Exception:
            db.rollback()
            failed += 1
    db.expire_all()
    result = model_health(db, principal.tenant_id)
    result["rechecked"] = len(held) - failed
    return result


@router.post("/model-health/recheck")
async def recheck_held_applications(principal: Principal = Depends(manager), db: Session = Depends(get_db)):
    if model_health(db, principal.tenant_id)["status"] == "PAUSED":
        raise HTTPException(409, "Automation is paused. Resume it first.")
    return await recheck_held(db, principal)
