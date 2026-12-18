"""Tenant-scoped human review queue and append-only review events."""
import uuid
import re
import os
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from api.auth import Principal, require
from utils.db_utils import get_db
from utils.review_models import ReviewCase, ReviewEvent
from utils.evaluation_requests import payload_hash
from agents.decision_engine import DecisionRecord, HumanReview, parse_record, project_record

router=APIRouter()
read_access=require("reviewer","supervisor","auditor")
write_access=require("reviewer","supervisor")


def get_case(db,application_id,principal):
    case=db.query(ReviewCase).filter_by(application_id=application_id,tenant_id=principal.tenant_id).first()
    if not case: raise HTTPException(404,"Review case not found")
    return case


def case_json(case):
    record=case.current_response["decision_record"]
    return {"application_id":case.application_id,"status":case.status,"assignee":case.assignee,
        "version":case.version,"created_at":case.created_at.isoformat(),"updated_at":case.updated_at.isoformat(),
        "decision":record["decision"],"reason_codes":record["reason_codes"],"response":case.current_response}


@router.get("/review-cases")
def queue(status: Literal["OPEN","IN_REVIEW","INFORMATION_REQUIRED","AUTO_DECIDED","RESOLVED"]="OPEN",
          offset: int=Query(0,ge=0),limit: int=Query(50,ge=1,le=200),
          principal:Principal=Depends(read_access),db:Session=Depends(get_db)):
    query=db.query(ReviewCase).filter_by(tenant_id=principal.tenant_id,status=status)
    return {"total":query.count(),"cases":[case_json(c) for c in query.order_by(ReviewCase.created_at,ReviewCase.application_id).offset(offset).limit(limit)]}


@router.get("/review-cases/{application_id}")
def detail(application_id:str,principal:Principal=Depends(read_access),db:Session=Depends(get_db)):
    case=get_case(db,application_id,principal)
    events=db.query(ReviewEvent).filter_by(tenant_id=principal.tenant_id,application_id=application_id).order_by(ReviewEvent.after_version).all()
    return {**case_json(case),"application_data":case.application_data,"original_response":case.original_response,
        "events":[{"id":e.id,"actor":e.actor,"roles":e.actor_roles,"action":e.action,
            "justification":e.justification,"reason_codes":e.reason_codes,"evidence_refs":e.evidence_refs,
            "timestamp":e.timestamp.isoformat(),"before_version":e.before_version,"after_version":e.after_version,
            "prior_decision_id":e.prior_decision_id,"resulting_response":e.resulting_response,"application_data":e.application_data} for e in events]}


@router.get("/applications/{application_id}/decision")
def current_decision(application_id:str,principal:Principal=Depends(require("integrator","reviewer","supervisor","auditor")),db:Session=Depends(get_db)):
    return get_case(db,application_id,principal).current_response


class Action(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    request_id:str=Field(min_length=8,max_length=128)
    expected_version:int=Field(ge=1)
    action:Literal["CLAIM","TAKE_OVER","RELEASE","REQUEST_INFORMATION","ACCEPT","OVERRIDE"]
    justification:str=Field(min_length=10,max_length=10000)
    reason_codes:list[str]=Field(min_length=1,max_length=20)
    evidence_refs:list[str]=Field(default_factory=list,max_length=100)
    decision:Literal["APPROVED","REJECTED"]|None=None

    @field_validator("reason_codes")
    @classmethod
    def valid_codes(cls,values):
        if any(not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}",value) for value in values):
            raise ValueError("Use uppercase reason codes, 2-64 characters")
        return values

    @field_validator("evidence_refs")
    @classmethod
    def valid_refs(cls,values):
        if any(not value.strip() or len(value)>512 for value in values):
            raise ValueError("Evidence references must be nonempty identifiers, up to 512 characters")
        return values


def replay(db,principal,request_id,hashed,application_id):
    event=db.query(ReviewEvent).filter_by(tenant_id=principal.tenant_id,request_id=request_id).first()
    if event:
        if event.request_hash!=hashed or event.actor!=principal.user_id or event.application_id!=application_id:
            raise HTTPException(409,"Review request ID was used for a different action")
        return event.result


def persist_action(db,case,principal,body,hashed,response,status,assignee,action=None,application_data=None):
    previous=case.version
    now=datetime.utcnow()
    count=db.query(ReviewCase).filter_by(application_id=case.application_id,tenant_id=principal.tenant_id,version=body.expected_version).update(
        {"version":previous+1,"status":status,"assignee":assignee,"updated_at":now,
         "current_response":response,"application_data":application_data if application_data is not None else case.application_data},synchronize_session=False)
    if count!=1: raise HTTPException(409,"Case changed; reload before acting")
    from monitoring.service import store_observation
    store_observation(db,principal.tenant_id,application_data if application_data is not None else case.application_data,response)
    result={"application_id":case.application_id,"version":previous+1,"status":status,"assignee":assignee,"response":response}
    event=ReviewEvent(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,application_id=case.application_id,
        request_id=body.request_id,request_hash=hashed,actor=principal.user_id,actor_roles=list(principal.roles),
        action=action or body.action,justification=body.justification,reason_codes=body.reason_codes,evidence_refs=body.evidence_refs,
        before_version=previous,after_version=previous+1,prior_decision_id=case.current_response["decision_record"]["decision_id"],
        resulting_response=response,result=result,
        application_data=application_data if application_data is not None else case.application_data)
    db.add(event)
    db.commit()
    return result


@router.post("/review-cases/{application_id}/actions")
def act(application_id:str,body:Action,principal:Principal=Depends(write_access),db:Session=Depends(get_db)):
    hashed=payload_hash(body.model_dump(mode="json"))
    cached=replay(db,principal,body.request_id,hashed,application_id)
    if cached: return cached
    case=get_case(db,application_id,principal)
    if case.version!=body.expected_version: raise HTTPException(409,"Case version is stale")
    if case.status=="RESOLVED": raise HTTPException(409,"Case is already resolved")
    response=case.current_response
    status,assignee=case.status,case.assignee
    if body.action in {"CLAIM","TAKE_OVER"}:
        if body.action=="TAKE_OVER" and "supervisor" not in principal.roles:
            raise HTTPException(403,"Supervisor role required to take over a case")
        if body.action=="CLAIM" and assignee and assignee!=principal.user_id: raise HTTPException(409,"Case is assigned to another reviewer")
        assignee,status=principal.user_id,"IN_REVIEW"
    else:
        if assignee!=principal.user_id: raise HTTPException(409,"Claim the case before acting")
        if body.action=="RELEASE": assignee,status=None,"OPEN"
        elif body.action=="REQUEST_INFORMATION": status="INFORMATION_REQUIRED"
        else:
            prior=parse_record(response["decision_record"])
            if body.action=="OVERRIDE" and "supervisor" not in principal.roles:
                raise HTTPException(403,"Supervisor role required for overrides")
            if body.action=="ACCEPT":
                if prior.decision=="REVIEW_REQUIRED": raise HTTPException(409,"Resolve required checks before accepting a recommendation")
                outcome=prior.decision
                if body.decision is not None and body.decision!=outcome: raise HTTPException(422,"Accept cannot change the recommendation")
            else:
                if body.decision is None: raise HTTPException(422,"Override requires an explicit decision")
                outcome=body.decision
            if outcome=="APPROVED":
                if prior.score_semantics!="DEFAULT_PROBABILITY":
                    raise HTTPException(409,"Re-evaluate this historical approval-label decision under the calibrated PD model")
                try:
                    from serving.service import fence_model
                    fence_model(db,principal.tenant_id,prior.model_reference,data_mode=prior.data_mode,expected_evidence=prior.pd_policy_evidence)
                    from utils.cashflow_store import fence_assessment
                    fence_assessment(db,case.application_data,prior.cashflow_assessment)
                    from monitoring.service import fence_assessment as fence_monitoring
                    fence_monitoring(db,principal.tenant_id,prior.monitoring_assessment)
                except (ValueError,KeyError,TypeError,OSError):
                    db.rollback()
                    raise HTTPException(409,"Model, monitoring or cash-flow evidence changed; re-evaluate before approval")
                if prior.timestamp.date()!=datetime.utcnow().date():
                    raise HTTPException(409,"Re-evaluate stale evidence before approval")
                if prior.policy_evidence:
                    current_context=prior.policy_evidence.context.model_copy(update={"as_of":datetime.utcnow().date()})
                    if any(not citation.applies(current_context) for citation in prior.policy_evidence.citations):
                        raise HTTPException(409,"Policy evidence expired; re-evaluate before approval")
                    try:
                        from rules.policy_evidence import load_snapshot
                        _, checksum=load_snapshot(os.environ["POLICY_SNAPSHOT_PATH"])
                        if checksum!=prior.policy_evidence.snapshot_sha256: raise ValueError()
                    except (OSError,KeyError,ValueError):
                        raise HTTPException(409,"Active policy snapshot changed or is unavailable; re-evaluate")
            raw=prior.model_dump(mode="json",exclude={"loan_eligible"})
            raw.update(decision=outcome,decision_id="DEC-"+uuid.uuid4().hex,timestamp=datetime.utcnow().isoformat()+"Z",
                decision_source="HUMAN",reason_codes=["HUMAN_"+body.action,*body.reason_codes],reasons=[body.justification],
                human_review=HumanReview(actor=principal.user_id,tenant_id=principal.tenant_id,action=body.action,
                    justification=body.justification,parent_decision_id=prior.decision_id,evidence_refs=tuple(body.evidence_refs)).model_dump(mode="json"))
            try: record=DecisionRecord.model_validate(raw)
            except ValueError: raise HTTPException(409,"Approval requires completed mandatory checks; re-evaluate corrected evidence first")
            from api.routes.evaluate import _normalize_to_schema
            from api.schemas import FinalDecisionResponse
            response=FinalDecisionResponse(**_normalize_to_schema(project_record(record,risk=response["risk_assessment"],compliance=response["compliance_result"]),application_id)).model_dump(mode="json")
            status="RESOLVED"
    try:
        return persist_action(db,case,principal,body,hashed,response,status,assignee)
    except HTTPException:
        db.rollback();raise
    except IntegrityError:
        db.rollback()
        cached=replay(db,principal,body.request_id,hashed,application_id)
        if cached:return cached
        raise HTTPException(409,"Concurrent review action; reload the case")
    except SQLAlchemyError:
        db.rollback();raise HTTPException(503,"Review action could not be recorded")


from api.schemas import LoanApplicationRequest


class Reevaluation(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    request_id:str=Field(min_length=8,max_length=128)
    expected_version:int=Field(ge=1)
    justification:str=Field(min_length=10,max_length=10000)
    reason_codes:list[str]=Field(min_length=1,max_length=20)
    evidence_refs:list[str]=Field(min_length=1,max_length=100)
    application:LoanApplicationRequest
    action:Literal["REEVALUATE"]="REEVALUATE"
    _codes=field_validator("reason_codes")(Action.valid_codes.__func__)
    _refs=field_validator("evidence_refs")(Action.valid_refs.__func__)


@router.post("/review-cases/{application_id}/reevaluate")
def reevaluate(application_id:str,body:Reevaluation,principal:Principal=Depends(write_access),db:Session=Depends(get_db)):
    hashed=payload_hash(body.model_dump(mode="json"))
    cached=replay(db,principal,body.request_id,hashed,application_id)
    if cached:return cached
    case=get_case(db,application_id,principal)
    if case.version!=body.expected_version or case.assignee!=principal.user_id or case.status=="RESOLVED":
        raise HTTPException(409,"Claim the current unresolved case before re-evaluation")
    data=body.application.model_dump(mode="json",exclude_unset=True)
    subject=case.application_data.get("borrower_subject_id")
    if subject and data.get("borrower_subject_id")!=subject:
        raise HTTPException(409,"Borrower identity is bound to this case; retain its subject ID or create a new application")
    data["application_id"]=application_id
    data["_tenant_id"]=principal.tenant_id
    from api.routes.evaluate import _get_orchestrator, _normalize_to_schema
    from api.schemas import FinalDecisionResponse
    try:
        raw=_get_orchestrator().evaluate_application(data)
        from utils.cashflow_store import guard_response
        from monitoring.service import guard_response as guard_monitoring
        from serving.service import guard_response as guard_model
        response=guard_monitoring(db,principal.tenant_id,data,
            guard_model(db,principal.tenant_id,data,
                guard_response(db,data,FinalDecisionResponse(**_normalize_to_schema(raw,application_id))))).model_dump(mode="json")
        return persist_action(db,case,principal,body,hashed,response,"IN_REVIEW",principal.user_id,application_data=data)
    except HTTPException:
        db.rollback();raise
    except IntegrityError:
        db.rollback()
        cached=replay(db,principal,body.request_id,hashed,application_id)
        if cached:return cached
        raise HTTPException(409,"Case changed during re-evaluation")
    except Exception:
        db.rollback();raise HTTPException(503,"Re-evaluation could not be recorded; retry the same request ID")
