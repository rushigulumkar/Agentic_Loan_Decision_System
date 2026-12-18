"""Authenticated, persisted recourse simulations; never changes a live loan decision."""
import asyncio
import uuid
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from api.auth import Principal, require
from api.routes.reviews import get_case
from agents.recourse import RecourseRequest, generate_recourse
from utils.db_utils import get_db
from utils.review_models import RecourseRun, ReviewCase
from utils.evaluation_requests import payload_hash

router=APIRouter()


def replay(db,principal,application_id,request_id,hashed):
    row=db.query(RecourseRun).filter_by(tenant_id=principal.tenant_id,request_id=request_id).first()
    if row:
        if row.application_id!=application_id or row.request_hash!=hashed or row.actor!=principal.user_id:
            raise HTTPException(409,"Recourse request ID already used for a different request")
        return row.report


@router.post("/review-cases/{application_id}/recourse")
async def propose(application_id:str,body:RecourseRequest,
    principal:Principal=Depends(require("integrator","reviewer","supervisor")),db:Session=Depends(get_db)):
    return await create_proposal(application_id,body,principal,db)


async def create_proposal(application_id,body,principal,db,*,borrower_product=None):
    from functools import partial
    from api.portal import prepare_offer_candidate, load_product
    from rules.policy_evidence import digest
    candidate_preparer=partial(prepare_offer_candidate,product=borrower_product) if borrower_product else None
    hashed=payload_hash({"request":body.model_dump(mode="json"),"borrower_product":borrower_product}) if borrower_product else payload_hash(body.model_dump(mode="json"))
    cached=replay(db,principal,application_id,body.request_id,hashed)
    if cached:return cached
    case=get_case(db,application_id,principal)
    if case.version!=body.expected_version:raise HTTPException(409,"Case version changed; reload before searching")
    original=case.current_response
    application={**case.application_data,"_tenant_id":principal.tenant_id}
    from api.routes.evaluate import _get_orchestrator
    try:
        report=await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None,
            lambda:generate_recourse(application,original,body,_get_orchestrator(),candidate_preparer=candidate_preparer)),timeout=90)
    except asyncio.TimeoutError:
        raise HTTPException(503,"Recourse verification timed out; no options were recorded. Retry the same request ID.")
    except Exception:
        raise HTTPException(503,"Recourse verification unavailable; no options were recorded")
    identifier=uuid.uuid4().hex
    report.update(run_id=identifier,application_id=application_id,base_version=body.expected_version)
    report["input_constraints"]=body.model_dump(mode="json")
    if borrower_product is not None:
        if digest(load_product())!=digest(borrower_product):
            raise HTTPException(409,"Product pricing changed during search. Find options again.")
        report["borrower_product"]=borrower_product
        report["borrower_product_sha256"]=digest(borrower_product)
        report["assumptions"][0]="Borrower product amount steps and current product fees applied before every full decision check."
    try:
        from agents.decision_engine import parse_record
        from utils.cashflow_store import fence_assessment
        for option in report["options"]:
            try:
                from serving.service import fence_model
                pinned=parse_record(option["verification_response"]["decision_record"])
                if pinned.score_semantics=="DEFAULT_PROBABILITY":
                    fence_model(db,principal.tenant_id,pinned.model_reference,data_mode=pinned.data_mode,expected_evidence=pinned.pd_policy_evidence)
            except (ValueError,KeyError,TypeError,OSError):
                raise HTTPException(409,"Active PD release changed during search; re-evaluate")
            assessment=parse_record(option["verification_response"]["decision_record"]).cashflow_assessment
            try:fence_assessment(db,option["scenario_application"],assessment)
            except (ValueError,KeyError,TypeError,OSError):
                raise HTTPException(409,"Cash-flow consent/evidence changed during search; re-evaluate")
            try:
                from monitoring.service import fence_assessment as fence_monitoring
                fence_monitoring(db,principal.tenant_id,parse_record(option["verification_response"]["decision_record"]).monitoring_assessment)
            except (ValueError,KeyError,TypeError,OSError):
                raise HTTPException(409,"Monitoring controls changed during search; re-evaluate")
        # A short compare-and-swap fence serializes persistence against review changes.
        count=db.query(ReviewCase).filter_by(application_id=application_id,tenant_id=principal.tenant_id,
            version=body.expected_version).update({"version":body.expected_version},synchronize_session=False)
        if count!=1:raise HTTPException(409,"Case changed during recourse verification; request a new search")
        db.add(RecourseRun(id=identifier,tenant_id=principal.tenant_id,application_id=application_id,
            actor=principal.user_id,request_id=body.request_id,request_hash=hashed,base_version=body.expected_version,
            request=body.model_dump(mode="json"),base_response=original,base_application_data=application,report=report))
        db.commit()
        return report
    except HTTPException:
        db.rollback();raise
    except IntegrityError:
        db.rollback()
        cached=replay(db,principal,application_id,body.request_id,hashed)
        if cached:return cached
        raise HTTPException(409,"Concurrent recourse request; reload the case")
    except SQLAlchemyError:
        db.rollback();raise HTTPException(503,"Recourse report could not be recorded")


@router.get("/review-cases/{application_id}/recourse/{run_id}")
def retrieve_report(application_id:str,run_id:str,
    principal:Principal=Depends(require("integrator","reviewer","supervisor","auditor")),db:Session=Depends(get_db)):
    get_case(db,application_id,principal)
    row=db.query(RecourseRun).filter_by(id=run_id,application_id=application_id,tenant_id=principal.tenant_id).first()
    if not row:raise HTTPException(404,"Recourse report not found")
    return row.report


@router.get("/review-cases/{application_id}/recourse")
def list_reports(application_id:str,
    principal:Principal=Depends(require("integrator","reviewer","supervisor","auditor")),db:Session=Depends(get_db)):
    get_case(db,application_id,principal)
    query=db.query(RecourseRun).filter_by(application_id=application_id,tenant_id=principal.tenant_id)
    return {"total":query.count(),"runs":[{"run_id":row.id,"base_version":row.base_version,
        "status":row.report["status"],"created_at":row.created_at.isoformat(),"options":len(row.report["options"])}
        for row in query.order_by(RecourseRun.created_at.desc()).limit(50)]}
