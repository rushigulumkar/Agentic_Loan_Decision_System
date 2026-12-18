"""Consent ledger and authenticated provider-statement imports."""
import uuid
from datetime import datetime,timezone
from fastapi import APIRouter,Depends,HTTPException,Header
from pydantic import BaseModel,ConfigDict,Field,model_validator
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError,SQLAlchemyError
from api.auth import Principal,require
from utils.db_utils import get_db
from utils.review_models import CashflowConsent,CashflowEvidence
from utils.cashflow_store import naive,validate_consent,fence_consent,verify_receipt
from agents.cashflow import Statement,verify_signature
from rules.policy_evidence import digest

router=APIRouter()


class Grant(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    request_id:str=Field(min_length=8,max_length=128)
    tenant_id:str=Field(min_length=1,max_length=128)
    subject_id:str=Field(min_length=1,max_length=128)
    provider_id:str=Field(min_length=1,max_length=128)
    purpose:str=Field(pattern="^CREDIT_UNDERWRITING$")
    consent_evidence_ref:str=Field(min_length=1,max_length=512)
    account_refs:list[str]=Field(min_length=1,max_length=20)
    data_start:datetime
    data_end:datetime
    expires_at:datetime

    @model_validator(mode="after")
    def valid(self):
        if any(d.tzinfo is None for d in (self.data_start,self.data_end,self.expires_at)):raise ValueError("Use timezone-aware dates")
        if not self.data_start<self.data_end<self.expires_at:raise ValueError("Invalid data/consent interval")
        if any(d.astimezone(timezone.utc).time()!=datetime.min.time() for d in (self.data_start,self.data_end)):
            raise ValueError("Data coverage uses UTC midnight boundaries")
        if len(set(self.account_refs))!=len(self.account_refs) or any(not a.strip() for a in self.account_refs):raise ValueError("Invalid account scope")
        return self


def consent_json(c):
    return {"consent_id":c.id,"subject_id":c.subject_id,"provider_id":c.provider_id,"purpose":c.purpose,
        "account_refs":c.account_refs,"data_start":c.data_start.isoformat()+"Z","data_end":c.data_end.isoformat()+"Z",
        "granted_at":c.granted_at.isoformat()+"Z","expires_at":c.expires_at.isoformat()+"Z",
        "revoked_at":c.revoked_at.isoformat()+"Z" if c.revoked_at else None,"version":c.version,
        "consent_evidence_ref":c.evidence_ref,
        "active":c.revoked_at is None and c.granted_at<=datetime.utcnow()<c.expires_at}


@router.get("/cashflow/consents/{consent_id}")
def consent_status(consent_id:str,principal:Principal=Depends(require("integrator","reviewer","supervisor","auditor")),
                   db:Session=Depends(get_db)):
    row=db.query(CashflowConsent).filter_by(id=consent_id,tenant_id=principal.tenant_id).first()
    if not row:raise HTTPException(404,"Consent not found")
    return consent_json(row)


@router.post("/cashflow/consents")
def grant(body:Grant,signature:str=Header(alias="X-Consent-Signature"),
          principal:Principal=Depends(require("integrator")),db:Session=Depends(get_db)):
    if body.tenant_id!=principal.tenant_id:raise HTTPException(404,"Consent not found")
    try:verify_signature(body,signature)
    except (ValueError,TypeError):raise HTTPException(422,"Consent provider attestation is invalid")
    hashed=digest(body.model_dump(mode="json"))
    def existing():
        row=db.query(CashflowConsent).filter_by(tenant_id=principal.tenant_id,request_id=body.request_id).first()
        if row and (row.request_hash!=hashed or row.actor!=principal.user_id):raise HTTPException(409,"Consent request ID conflict")
        return row
    prior=existing()
    if prior:return consent_json(prior)
    now=datetime.now(timezone.utc)
    if not body.data_end<=now<body.expires_at or (body.expires_at-now).total_seconds()>90*86400:
        raise HTTPException(422,"New consent requires a historical data window and an expiry within 90 days")
    row=CashflowConsent(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,subject_id=body.subject_id,
        provider_id=body.provider_id,request_id=body.request_id,request_hash=hashed,actor=principal.user_id,
        purpose=body.purpose,evidence_ref=body.consent_evidence_ref,account_refs=body.account_refs,
        attestation=body.model_dump(mode="json"),signature=signature,
        data_start=naive(body.data_start),data_end=naive(body.data_end),granted_at=datetime.utcnow(),expires_at=naive(body.expires_at),version=1)
    try:db.add(row);db.commit();return consent_json(row)
    except IntegrityError:
        db.rollback();prior=existing()
        if prior:return consent_json(prior)
        raise HTTPException(409,"Concurrent consent registration")
    except SQLAlchemyError:db.rollback();raise HTTPException(503,"Consent could not be recorded")


@router.post("/cashflow/consents/{consent_id}/revoke")
def revoke(consent_id:str,principal:Principal=Depends(require("integrator","reviewer","supervisor")),db:Session=Depends(get_db)):
    row=db.query(CashflowConsent).filter_by(id=consent_id,tenant_id=principal.tenant_id).first()
    if not row:raise HTTPException(404,"Consent not found")
    try:
        db.query(CashflowConsent).filter_by(id=consent_id,tenant_id=principal.tenant_id,revoked_at=None).update(
            {"revoked_at":datetime.utcnow(),"revoked_by":principal.user_id,"version":CashflowConsent.version+1},synchronize_session=False)
        db.commit();db.refresh(row);return consent_json(row)
    except SQLAlchemyError:db.rollback();raise HTTPException(503,"Revocation could not be recorded")


@router.post("/cashflow/statements")
def ingest(body:Statement,signature:str=Header(alias="X-Provider-Signature"),
    principal:Principal=Depends(require("integrator")),db:Session=Depends(get_db)):
    if body.tenant_id!=principal.tenant_id:raise HTTPException(404,"Consent not found")
    consent=db.query(CashflowConsent).filter_by(id=body.consent_id,tenant_id=principal.tenant_id).first()
    if not consent:raise HTTPException(404,"Consent not found")
    try:verify_receipt(consent);verify_signature(body,signature);validate_consent(consent,body,principal.tenant_id,body.subject_id)
    except (ValueError,KeyError,TypeError):raise HTTPException(422,"Statement signature or consent scope is invalid")
    checksum=digest(body.model_dump(mode="json"))
    prior=db.query(CashflowEvidence).filter_by(tenant_id=principal.tenant_id,provider_id=body.provider_id,provider_statement_id=body.provider_statement_id).first()
    if prior:
        if prior.payload_sha256!=checksum:raise HTTPException(409,"Provider statement ID reused with different content")
        return {"evidence_id":prior.id,"sha256":prior.payload_sha256}
    row=CashflowEvidence(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,consent_id=body.consent_id,
        provider_id=body.provider_id,provider_statement_id=body.provider_statement_id,actor=principal.user_id,
        payload_sha256=checksum,signature=signature,payload=body.model_dump(mode="json"))
    try:
        fence_consent(db,consent.id,principal.tenant_id,consent.version)
        db.add(row);db.commit();return {"evidence_id":row.id,"sha256":checksum}
    except ValueError:db.rollback();raise HTTPException(409,"Consent changed during ingestion")
    except IntegrityError:db.rollback();raise HTTPException(409,"Concurrent statement ingestion; retry")
    except SQLAlchemyError:db.rollback();raise HTTPException(503,"Statement evidence could not be recorded")
