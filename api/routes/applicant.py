"""Borrower page API: apply, connect bank, check status, answer the loan manager.

No bearer credential: the borrower proves access with an application ID and PIN.
Applications are evaluated by the same authoritative engine as integrator calls,
under the configured portal tenant (APPLICANT_TENANT_ID).
"""
import asyncio
import re
import secrets
import uuid
from datetime import date, datetime
from types import SimpleNamespace
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from api import portal
from api.auth import Principal
from utils.db_utils import get_db
from utils.evaluation_requests import payload_hash
from utils.review_models import ApplicantBankLink, ApplicantFile, EvaluationRequest, ReviewCase

router = APIRouter(prefix="/applicant")
SERVICE_USER = "applicant-portal"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Figures(Strict):
    monthly_income_inr: float = Field(gt=0, le=10_000_000)
    existing_monthly_obligations_inr: float = Field(ge=0, le=10_000_000)
    essential_monthly_expenses_inr: float = Field(ge=0, le=10_000_000)


class Terms(Figures):
    requested_amount_inr: float = Field(gt=0)
    tenure_months: int = Field(ge=6, le=360)
    employment_type: Literal["salaried", "self_employed", "business", "other"]


class Application(Terms):
    request_key: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=120)
    age_years: int = Field(ge=18, le=100)
    gender: Literal["Male", "Female", "Other"]
    pin_code: str = Field(pattern=r"^[1-9][0-9]{5}$")
    id_type: Literal["PAN", "AADHAAR"]
    id_number: str = Field(min_length=10, max_length=14)
    pep: bool
    kfs_acknowledged: Literal[True]
    bank_link_id: Optional[str] = Field(default=None, min_length=16, max_length=64)

    @model_validator(mode="after")
    def valid_id(self):
        number = self.id_number.replace(" ", "").upper()
        if self.id_type == "PAN" and not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", number):
            raise ValueError("Enter a valid PAN, e.g. ABCDE1234F")
        if self.id_type == "AADHAAR" and not re.fullmatch(r"[2-9][0-9]{11}", number):
            raise ValueError("Enter a valid 12-digit Aadhaar number")
        self.id_number = number
        return self


class Access(Strict):
    application_id: str = Field(min_length=4, max_length=64)
    pin: str = Field(pattern=r"^[0-9]{6}$")

    @field_validator("application_id")
    @classmethod
    def upper(cls, value):
        return value.upper()


class BankLink(Figures):
    consent: Literal[True]
    application_id: Optional[str] = Field(default=None, max_length=64)
    pin: Optional[str] = Field(default=None, pattern=r"^[0-9]{6}$")


class Update(Terms):
    pin: str = Field(pattern=r"^[0-9]{6}$")
    request_id: str = Field(min_length=8, max_length=128)
    bank_link_id: Optional[str] = Field(default=None, min_length=16, max_length=64)


class OfferAnswer(Strict):
    pin: str = Field(pattern=r"^[0-9]{6}$")
    request_id: str = Field(min_length=8, max_length=128)
    accept: bool


def tenant_or_503() -> str:
    try:
        return portal.portal_tenant()
    except LookupError:
        raise HTTPException(503, "Applications are not open")


def service(tenant: str) -> Principal:
    return Principal(SERVICE_USER, tenant, ("integrator",))


def open_file(db, tenant, application_id, pin):
    file = db.query(ApplicantFile).filter_by(application_id=application_id.upper(), tenant_id=tenant).first()
    if file is None or not portal.check_pin(pin, file.pin_hash):
        raise HTTPException(404, "Application ID or PIN is incorrect")
    case = db.query(ReviewCase).filter_by(application_id=file.application_id, tenant_id=tenant).first()
    if case is None:
        raise HTTPException(404, "Application ID or PIN is incorrect")
    return file, case


def use_link(db, tenant, link_id, subject=None):
    link = db.query(ApplicantBankLink).filter_by(id=link_id, tenant_id=tenant).first()
    if link is None or link.used_at is not None:
        raise HTTPException(409, "Bank connection expired. Connect your bank again.")
    if subject is not None and link.subject_id != subject:
        raise HTTPException(409, "Bank connection belongs to another application")
    link.used_at = datetime.utcnow()
    return link


def terms(body: Terms, product: dict) -> dict:
    try:
        q = portal.quote(body.requested_amount_inr, body.tenure_months, product)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return {"requested_amount_inr": float(body.requested_amount_inr), "tenure_months": body.tenure_months,
            "interest_rate_annual_pct": float(product["interest_rate_annual_pct"]), "interest_type": product["interest_type"],
            "processing_fee_inr": q["processing_fee_inr"], "other_charges_inr": q["other_charges_inr"], "apr_pct": q["apr_pct"],
            "monthly_income_inr": float(body.monthly_income_inr),
            "existing_monthly_obligations_inr": float(body.existing_monthly_obligations_inr),
            "essential_monthly_expenses_inr": float(body.essential_monthly_expenses_inr),
            "employment_type": body.employment_type}


async def recheck(db, case, data, tenant, request_id, code, justification, principal=None, release_automated=False):
    """Re-evaluate the case. Borrower-triggered re-checks stay with the loan manager;
    with ``release_automated`` an untouched case whose re-check is decisive returns to
    automated status (used when the manager resumes automation after a drift hold)."""
    from api.routes.evaluate import _get_orchestrator, _normalize_to_schema
    from api.routes.reviews import persist_action
    from api.schemas import FinalDecisionResponse
    from utils.cashflow_store import guard_response
    from serving.service import guard_response as guard_model
    from monitoring.service import guard_response as guard_monitoring
    data = {k: v for k, v in data.items() if k != "_tenant_id"}
    data.update(application_id=case.application_id, _tenant_id=tenant)
    raw = await asyncio.get_running_loop().run_in_executor(None, _get_orchestrator().evaluate_application, data)
    response = guard_monitoring(db, tenant, data, guard_model(db, tenant, data,
        guard_response(db, data, FinalDecisionResponse(**_normalize_to_schema(raw, case.application_id))))).model_dump(mode="json")
    body = SimpleNamespace(request_id=request_id, expected_version=case.version, justification=justification,
                           reason_codes=[code], evidence_refs=["applicant-portal"], action="REEVALUATE")
    hashed = payload_hash({"request_id": request_id, "application": data, "code": code})
    status = "IN_REVIEW" if case.assignee else "OPEN"
    if release_automated and not case.assignee and response["decision"] != "REVIEW_REQUIRED":
        status = "AUTO_DECIDED"
    return persist_action(db, case, principal or service(tenant), body, hashed, response, status, case.assignee,
                          action="REEVALUATE", application_data=data)


# ── Endpoints ──────────────────────────────────────────────────────────────

@router.get("/product")
def product(request: Request):
    tenant_or_503()
    item = portal.load_product()
    return {k: item[k] for k in ("loan_type", "interest_rate_annual_pct", "interest_type", "processing_fee_pct",
                                 "minimum_amount_inr", "maximum_amount_inr", "amount_step_inr", "tenure_options_months")} | {
        "bank_available": portal.connectors(request.app).bank_available,
        "mode": portal.connectors(request.app).mode}


@router.get("/quote")
def get_quote(amount: float, tenure: int):
    tenant_or_503()
    try:
        return portal.quote(amount, tenure)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.post("/bank-link")
async def bank_link(body: BankLink, request: Request, db: Session = Depends(get_db)):
    tenant = tenant_or_503()
    link = portal.connectors(request.app).link_bank
    if link is None:
        raise HTTPException(503, "Bank connection isn't set up yet")
    if body.application_id:
        if not body.pin:
            raise HTTPException(422, "PIN required")
        _, case = open_file(db, tenant, body.application_id, body.pin)
        subject = case.application_data.get("borrower_subject_id")
    else:
        subject = "portal-" + uuid.uuid4().hex
    try:
        evidence_id = await link(tenant, subject, body.model_dump(include={"monthly_income_inr",
            "existing_monthly_obligations_inr", "essential_monthly_expenses_inr"}))
    except Exception:
        raise HTTPException(503, "Bank connection failed. Try again.")
    row = ApplicantBankLink(id=secrets.token_urlsafe(24), tenant_id=tenant, subject_id=subject, evidence_id=evidence_id)
    db.add(row)
    db.commit()
    return {"link_id": row.id, "connected": True}


@router.post("/applications")
async def apply(body: Application, request: Request, db: Session = Depends(get_db)):
    tenant = tenant_or_503()
    if db.query(EvaluationRequest).filter_by(tenant_id=tenant, request_key=body.request_key).first():
        raise HTTPException(409, "Already submitted. Use your application ID and PIN.")
    item = portal.load_product()
    data = terms(body, item)
    if body.bank_link_id:
        link = use_link(db, tenant, body.bank_link_id)
        data.update(borrower_subject_id=link.subject_id, cashflow_evidence_id=link.evidence_id)
    else:
        data["borrower_subject_id"] = "portal-" + uuid.uuid4().hex
    identity = portal.connectors(request.app).identity(body.id_type, body.id_number)
    data.update(loan_type=item["loan_type"], age_years=body.age_years, gender=body.gender, pin_code=int(body.pin_code),
                pep_flag=body.pep, kfs_provided=True, ovd_type="PAN" if body.id_type == "PAN" else "Aadhaar",
                kyc_mode="Digital", application_date=date.today().isoformat())
    if identity.get("ovd_provided") is not None:
        data["ovd_provided"] = bool(identity["ovd_provided"])
    if identity.get("bureau_score") is not None:
        data["bureau_score"] = int(identity["bureau_score"])
    from api.routes.evaluate import evaluate_loan_application
    from api.schemas import LoanApplicationRequest
    response = await evaluate_loan_application(LoanApplicationRequest(**data), request, db, service(tenant), body.request_key)
    application_id = response.decision_record.application_id
    pin = portal.new_pin()
    try:
        db.add(ApplicantFile(application_id=application_id, tenant_id=tenant, pin_hash=portal.hash_pin(pin),
                             applicant_name=body.full_name, id_type=body.id_type, id_last4=body.id_number[-4:]))
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(503, "Your application was received but access could not be created. Contact the lender.")
    file, case = open_file(db, tenant, application_id, pin)
    return {"application_id": application_id, "pin": pin, "status": portal.borrower_view(case, file)}


@router.post("/status")
def status(body: Access, db: Session = Depends(get_db)):
    tenant = tenant_or_503()
    file, case = open_file(db, tenant, body.application_id, body.pin)
    return portal.borrower_view(case, file)


@router.post("/applications/{application_id}/update")
async def update(application_id: str, body: Update, db: Session = Depends(get_db)):
    tenant = tenant_or_503()
    file, case = open_file(db, tenant, application_id, body.pin)
    if case.status != "INFORMATION_REQUIRED":
        raise HTTPException(409, "No update was requested")
    data = {**case.application_data, **terms(body, portal.load_product())}
    if body.bank_link_id:
        link = use_link(db, tenant, body.bank_link_id, case.application_data.get("borrower_subject_id"))
        data["cashflow_evidence_id"] = link.evidence_id
    await recheck(db, case, data, tenant, body.request_id, "BORROWER_UPDATE",
                  "Borrower updated their details on the applicant page.")
    file.message = None
    db.commit()
    file, case = open_file(db, tenant, application_id, body.pin)
    return portal.borrower_view(case, file)


@router.post("/applications/{application_id}/offer")
async def answer_offer(application_id: str, body: OfferAnswer, db: Session = Depends(get_db)):
    tenant = tenant_or_503()
    file, case = open_file(db, tenant, application_id, body.pin)
    offer = dict(file.offer or {})
    if offer.get("status") != "PENDING" or case.status in ("AUTO_DECIDED", "RESOLVED"):
        raise HTTPException(409, "There is no open offer")
    if body.accept:
        from rules.policy_evidence import digest
        if offer.get("product_sha256")!=digest(portal.load_product()):
            raise HTTPException(409,"Offer pricing has changed. Ask the loan manager for updated terms.")
    offer.update(status="ACCEPTED" if body.accept else "DECLINED", answered_at=datetime.utcnow().isoformat() + "Z")
    if body.accept:
        await recheck(db, case, offer["application"], tenant, body.request_id, "OFFER_ACCEPTED",
                      "Borrower accepted the loan manager's revised offer.")
    file.offer = offer
    db.commit()
    file, case = open_file(db, tenant, application_id, body.pin)
    return portal.borrower_view(case, file)
