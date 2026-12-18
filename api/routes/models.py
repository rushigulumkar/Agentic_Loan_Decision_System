"""Explicit activation of locally packaged, validated calibrated PD releases."""
import uuid
from datetime import datetime
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError,SQLAlchemyError
from api.auth import Principal,require
from serving.service import read_release
from utils.db_utils import get_db
from utils.review_models import PDDeployment,PDDeploymentEvent
from rules.policy_evidence import digest,validate_result,EvidenceResult

router=APIRouter()


class Activation(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    request_id:str=Field(min_length=8,max_length=128)
    release_id:str=Field(pattern=r"^[A-Za-z0-9_-]{8,128}$")
    expected_generation:int=Field(ge=0)
    justification:str=Field(min_length=10,max_length=10000)
    evidence_ref:str=Field(min_length=1,max_length=512)


def pd_policy_values(release,checksum):
    return {"PD_DECISION_POLICY":{"release_sha256":checksum,"pd_threshold":release.pd_threshold,
        "outcome_definition":release.outcome_definition.model_dump(),"score_semantics":"DEFAULT_PROBABILITY"}}


def validate_pd_policy(release,checksum,expected=None):
    from agents.rag_agent import retrieve_feature_guidelines
    values=pd_policy_values(release,checksum)
    raw=retrieve_feature_guidelines({"loan_type":release.product},rule_values=values)
    evidence=EvidenceResult.model_validate(raw["evidence_result"]);validate_result(evidence,values)
    if (raw.get("retrieval_status")!="complete" or evidence.context.product!=release.product
        or any(b.source_type!="LENDER_POLICY" for b in evidence.bindings if b.rule=="PD_DECISION_POLICY")
        or expected and (evidence.snapshot_sha256!=expected.snapshot_sha256 or evidence.context!=expected.context)):
        raise ValueError("Reviewed applicable lender PD policy is required in the active snapshot")
    return evidence


@router.get("/models/pd")
def deployments(request:Request,principal:Principal=Depends(require("integrator","reviewer","supervisor","auditor")),db:Session=Depends(get_db)):
    rows=db.query(PDDeployment).filter_by(tenant_id=principal.tenant_id).all()
    result=[]
    for row in rows:
        item={"deployment_id":row.id,"product":row.product,"release_id":row.release_id,"release_sha256":row.release_sha256,
            "generation":row.generation,"activated_by":row.activated_by,"activated_at":row.activated_at.isoformat()+"Z"}
        try:
            release,_,_=read_release(row.release_id,expected_checksum=row.release_sha256,data_mode=getattr(request.app.state,"data_mode","LIVE"))
            item.update(status="AVAILABLE",score_semantics="DEFAULT_PROBABILITY",pd_threshold=release.pd_threshold,
                outcome_definition=release.outcome_definition.model_dump(),calibration_method=release.calibration_method,
                calibration_rows=release.calibration_rows,data_mode=release.data_mode,valid_until=release.valid_until.isoformat())
        except (ValueError,KeyError,TypeError,OSError):item["status"]="UNAVAILABLE"
        result.append(item)
    return {"deployments":result}


@router.post("/models/pd/activate")
def activate(body:Activation,request:Request,principal:Principal=Depends(require("supervisor")),db:Session=Depends(get_db)):
    hashed=digest(body.model_dump(mode="json"))
    def replay():
        event=db.query(PDDeploymentEvent).filter_by(tenant_id=principal.tenant_id,request_id=body.request_id).first()
        if event and (event.request_hash!=hashed or event.actor!=principal.user_id):raise HTTPException(409,"Model activation request ID conflict")
        return event.result if event else None
    prior=replay()
    if prior:return prior
    try:
        mode=getattr(request.app.state,"data_mode","LIVE")
        release,checksum,bundle=read_release(body.release_id,data_mode=mode)
        validate_pd_policy(release,checksum)
        row=db.query(PDDeployment).filter_by(tenant_id=principal.tenant_id,product=release.product).first()
        if row:
            changed=db.query(PDDeployment).filter_by(id=row.id,generation=body.expected_generation).update(
                {"release_id":release.release_id,"release_sha256":checksum,"generation":PDDeployment.generation+1,
                 "activated_by":principal.user_id,"activated_at":datetime.utcnow()},synchronize_session=False)
            if changed!=1:raise HTTPException(409,"PD deployment changed; reload the current generation")
            db.refresh(row)
        else:
            if body.expected_generation!=0:raise HTTPException(409,"Use generation 0 for a new PD deployment")
            row=PDDeployment(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,product=release.product,release_id=release.release_id,
                release_sha256=checksum,generation=1,activated_by=principal.user_id)
            db.add(row);db.flush()
        result={"deployment_id":row.id,"product":row.product,"release_id":row.release_id,"generation":row.generation,
            "release_sha256":checksum,"pd_threshold":release.pd_threshold,"score_semantics":"DEFAULT_PROBABILITY",
            "outcome_definition":release.outcome_definition.model_dump(),"data_mode":release.data_mode}
        db.add(PDDeploymentEvent(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,request_id=body.request_id,request_hash=hashed,
            actor=principal.user_id,justification=body.justification,evidence_ref=body.evidence_ref,result=result))
        db.commit();return result
    except HTTPException:db.rollback();raise
    except IntegrityError:
        db.rollback();prior=replay()
        if prior:return prior
        raise HTTPException(409,"Concurrent model activation; reload")
    except (ValueError,KeyError,TypeError,OSError) as exc:
        db.rollback();raise HTTPException(409,str(exc))
    except SQLAlchemyError:db.rollback();raise HTTPException(503,"PD activation could not be recorded")
