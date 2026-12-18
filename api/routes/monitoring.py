"""Authenticated monitoring governance; alerts are latched until evidenced resolution."""
import uuid
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException,Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from api.auth import Principal, require
from utils.db_utils import get_db
from utils.review_models import (MonitoringBaseline, MonitoringDeployment, MonitoringReport,
    MonitoringAlert, MonitoringOutcome, MonitoringEvent, ReviewCase, ReviewEvent)
from monitoring.contracts import Baseline, MonitorPolicy
from monitoring.service import (baseline_values, policy_evidence, lock_deployment, run_monitoring,
    naive, utcnow, alerts_for)
from rules.policy_evidence import digest

router=APIRouter()
read_access=require("integrator","reviewer","supervisor","auditor")


class Command(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    request_id:str=Field(min_length=8,max_length=128)
    justification:str=Field(min_length=10,max_length=10000)
    evidence_refs:list[str]=Field(min_length=1,max_length=50)


class Register(Command):
    baseline:Baseline
    policy:MonitorPolicy


class Activate(Command):
    baseline_id:str
    expected_generation:int=Field(ge=0)


class Run(Command):
    deployment_id:str
    expected_generation:int=Field(ge=1)


class Resolve(Run):
    clean_report_id:str


class Outcome(Command):
    application_id:str
    booking_decision_id:str
    defaulted:StrictBool
    booked_at:datetime
    observed_until:datetime
    horizon_days:int|None=Field(default=None,ge=1,le=1825)
    horizon_months:int|None=Field(default=None,ge=1,le=60)
    dpd_threshold:int=Field(default=90,ge=1,le=365)


def replay(db,principal,key,checksum):
    event=db.query(MonitoringEvent).filter_by(tenant_id=principal.tenant_id,request_id=key).first()
    if event:
        if event.request_hash!=checksum or event.actor!=principal.user_id:raise HTTPException(409,"Monitoring request ID conflict")
        return event.result


def execute(db,principal,body,action,callback):
    if any(not value.strip() or len(value)>512 for value in body.evidence_refs):raise HTTPException(422,"Use nonempty evidence references")
    checksum=digest({"action":action,"body":body.model_dump(mode="json")})
    prior=replay(db,principal,body.request_id,checksum)
    if prior:return prior
    try:
        result=callback()
        db.add(MonitoringEvent(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,request_id=body.request_id,
            request_hash=checksum,actor=principal.user_id,action=action,justification=body.justification,
            evidence_refs=body.evidence_refs,result=result))
        db.commit();return result
    except HTTPException:db.rollback();raise
    except IntegrityError:
        db.rollback();prior=replay(db,principal,body.request_id,checksum)
        if prior:return prior
        raise HTTPException(409,"Concurrent monitoring change; reload and retry")
    except (ValueError,KeyError,TypeError,OSError) as exc:
        db.rollback();raise HTTPException(409,str(exc))
    except SQLAlchemyError:
        db.rollback();raise HTTPException(503,"Monitoring change could not be recorded")


def deployment_json(db,dep):
    row=db.query(MonitoringBaseline).filter_by(id=dep.baseline_id,tenant_id=dep.tenant_id).one()
    report=db.get(MonitoringReport,dep.latest_report_id) if dep.latest_report_id else None
    return {"deployment_id":dep.id,"product":dep.product,"model_version":dep.model_version,
        "preprocessing_version":dep.preprocessing_version,"baseline_id":dep.baseline_id,"baseline_version":row.version,
        "baseline_sha256":row.checksum,"generation":dep.generation,"activated_at":dep.activated_at.isoformat()+"Z",
        "active_alerts":[alert_json(a) for a in alerts_for(db,dep)],"latest_report":report.payload if report else None,
        "latest_report_at":report.created_at.isoformat()+"Z" if report else None,
        "policy":row.policy,"reference":row.artifact}


def alert_json(alert):
    return {"alert_id":alert.id,"deployment_id":alert.deployment_id,"report_id":alert.report_id,"status":alert.status,
        "code":alert.code,"metric":alert.metric,"finding":alert.finding,"created_at":alert.created_at.isoformat()+"Z",
        "resolved_at":alert.resolved_at.isoformat()+"Z" if alert.resolved_at else None}


@router.get("/monitoring")
def summary(principal:Principal=Depends(read_access),db:Session=Depends(get_db)):
    deps=db.query(MonitoringDeployment).filter_by(tenant_id=principal.tenant_id).order_by(MonitoringDeployment.activated_at.desc()).limit(100).all()
    return {"deployments":[deployment_json(db,d) for d in deps],"configured":bool(deps)}


@router.get("/monitoring/alerts")
def alerts(principal:Principal=Depends(read_access),db:Session=Depends(get_db)):
    rows=db.query(MonitoringAlert).filter_by(tenant_id=principal.tenant_id).order_by(MonitoringAlert.created_at.desc()).limit(200).all()
    return {"alerts":[alert_json(a) for a in rows]}


@router.get("/monitoring/reports/{report_id}")
def report(report_id:str,principal:Principal=Depends(read_access),db:Session=Depends(get_db)):
    row=db.query(MonitoringReport).filter_by(id=report_id,tenant_id=principal.tenant_id).first()
    if not row:raise HTTPException(404,"Monitoring report not found")
    return {**row.payload,"input_sha256":row.input_sha256,"created_at":row.created_at.isoformat()+"Z"}


@router.get("/monitoring/events")
def events(principal:Principal=Depends(read_access),db:Session=Depends(get_db)):
    rows=db.query(MonitoringEvent).filter_by(tenant_id=principal.tenant_id).order_by(MonitoringEvent.created_at.desc()).limit(100).all()
    return {"events":[{"event_id":r.id,"actor":r.actor,"action":r.action,"justification":r.justification,
        "evidence_refs":r.evidence_refs,"timestamp":r.created_at.isoformat()+"Z","result":r.result} for r in rows]}


@router.post("/monitoring/baselines")
def register(body:Register,principal:Principal=Depends(require("supervisor")),db:Session=Depends(get_db)):
    def apply():
        baseline=body.baseline;policy=body.policy
        artifact=baseline.model_dump(mode="json");profile=policy.model_dump(mode="json")
        row=MonitoringBaseline(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,version=baseline.version,
            checksum=digest({"artifact":artifact,"policy":profile}),artifact=artifact,policy=profile,
            reviewed_by=principal.user_id,evidence_ref=body.evidence_refs[0],justification=body.justification)
        baseline_values(row)
        policy_evidence({"loan_type":baseline.product},policy)
        db.add(row);db.flush()
        return {"baseline_id":row.id,"sha256":row.checksum,"version":row.version,"reviewed_by":row.reviewed_by}
    return execute(db,principal,body,"REGISTER_BASELINE",apply)


@router.post("/monitoring/deployments/activate")
def activate(body:Activate,request:Request,principal:Principal=Depends(require("supervisor")),db:Session=Depends(get_db)):
    def apply():
        row=db.query(MonitoringBaseline).filter_by(id=body.baseline_id,tenant_id=principal.tenant_id).first()
        if not row:raise HTTPException(404,"Monitoring baseline not found")
        baseline,policy=baseline_values(row);policy_evidence({"loan_type":baseline.product},policy)
        if baseline.score_semantics!="DEFAULT_PROBABILITY":
            raise HTTPException(409,"New runtime monitoring requires a calibrated PD reference, not an approval-label reference")
        from serving.service import load_serving_model
        serving=load_serving_model({"_tenant_id":principal.tenant_id,"loan_type":baseline.product},
            data_mode=getattr(request.app.state,"data_mode","LIVE"))
        ref=serving.reference
        model_features={f.name for f in serving.bundle.feature_specs}
        if not model_features.issubset(set(policy.numeric_features)|set(policy.categorical_features)):
            raise HTTPException(409,"Monitoring must cover every application feature used by the calibrated PD model")
        if (baseline.model_version!=ref.model_version or baseline.preprocessing_version!=ref.preprocessing_version
            or baseline.outcome_definition!=ref.outcome_definition or policy.outcome_horizon_months!=ref.outcome_definition.horizon_months
            or policy.outcome_dpd_threshold!=ref.outcome_definition.dpd_threshold):
            raise HTTPException(409,"Monitoring baseline or target differs from the activated PD release")
        dep=db.query(MonitoringDeployment).filter_by(tenant_id=principal.tenant_id,product=baseline.product,
            model_version=baseline.model_version,preprocessing_version=baseline.preprocessing_version).first()
        if dep:
            lock_deployment(db,dep,body.expected_generation)
            dep.baseline_id=row.id;dep.generation+=1;dep.activated_at=datetime.utcnow();dep.latest_report_id=None
        else:
            if body.expected_generation!=0:raise HTTPException(409,"Expected generation 0 for a new deployment")
            dep=MonitoringDeployment(id=uuid.uuid4().hex,tenant_id=principal.tenant_id,product=baseline.product,
                model_version=baseline.model_version,preprocessing_version=baseline.preprocessing_version,
                baseline_id=row.id,generation=1)
            db.add(dep)
        db.flush()
        return deployment_json(db,dep)
    return execute(db,principal,body,"ACTIVATE_BASELINE",apply)


@router.post("/monitoring/runs")
def run(body:Run,principal:Principal=Depends(require("integrator","supervisor")),db:Session=Depends(get_db)):
    def apply():
        dep=db.query(MonitoringDeployment).filter_by(id=body.deployment_id,tenant_id=principal.tenant_id).first()
        if not dep:raise HTTPException(404,"Monitoring deployment not found")
        lock_deployment(db,dep,body.expected_generation)
        result=run_monitoring(db,dep)
        return {"report":result.payload,"generation":dep.generation,"deployment_id":dep.id}
    return execute(db,principal,body,"RUN_MONITORING",apply)


@router.post("/monitoring/alerts/{alert_id}/resolve")
def resolve(alert_id:str,body:Resolve,principal:Principal=Depends(require("supervisor")),db:Session=Depends(get_db)):
    def apply():
        alert=db.query(MonitoringAlert).filter_by(id=alert_id,tenant_id=principal.tenant_id).first()
        dep=db.query(MonitoringDeployment).filter_by(id=body.deployment_id,tenant_id=principal.tenant_id).first()
        if not alert or not dep or alert.deployment_id!=dep.id:raise HTTPException(404,"Monitoring alert not found")
        lock_deployment(db,dep,body.expected_generation)
        row=db.query(MonitoringReport).filter_by(id=body.clean_report_id,tenant_id=principal.tenant_id,deployment_id=dep.id).first()
        _,policy=baseline_values(db.get(MonitoringBaseline,dep.baseline_id))
        if (not row or row.id!=dep.latest_report_id or row.baseline_id!=dep.baseline_id or row.payload["status"]!="MEASURED"
            or row.payload.get("drift_status")!="MEASURED"
            or any(f["severity"]=="BLOCKING" for f in row.payload["findings"])
            or (datetime.utcnow()-row.created_at).total_seconds()>policy.maximum_report_age_hours*3600):
            raise HTTPException(409,"A fresh, sufficiently sized clean report under the current baseline is required")
        if alert.code.startswith("SUBGROUP_"):
            dimension=alert.metric.split(":")[0]
            subgroup=row.payload.get("fairness",{}).get(dimension,{})
            if subgroup.get("status")!="MEASURED":raise HTTPException(409,"Comparable subgroup evidence is still insufficient")
            if any(name in alert.code for name in ("GOOD_CAPTURE","BAD_RATE")):
                metric="good_capture_rate" if "GOOD_CAPTURE" in alert.code else "approved_bad_rate"
                if sum(g.get(metric) is not None for g in subgroup.get("groups",[]))<2:
                    raise HTTPException(409,"Comparable matured subgroup outcomes are still insufficient")
        if alert.status!="OPEN":raise HTTPException(409,"Alert was already resolved")
        alert.status="RESOLVED";alert.resolved_at=datetime.utcnow();dep.generation+=1;db.flush()
        return {"alert":alert_json(alert),"generation":dep.generation,"requires_reevaluation":True}
    return execute(db,principal,body,"RESOLVE_ALERT:"+alert_id,apply)


@router.post("/monitoring/outcomes")
def outcome(body:Outcome,principal:Principal=Depends(require("integrator")),db:Session=Depends(get_db)):
    def apply():
        if body.booked_at.tzinfo is None or body.observed_until.tzinfo is None:
            raise HTTPException(422,"Outcome dates require timezones")
        if (body.horizon_days is None)==(body.horizon_months is None):
            raise HTTPException(422,"Declare exactly one outcome horizon: calendar months or legacy days")
        if body.horizon_months is not None:
            import calendar
            number=body.booked_at.year*12+body.booked_at.month-1+body.horizon_months
            year,month=divmod(number,12);month+=1
            end=body.booked_at.replace(year=year,month=month,day=min(body.booked_at.day,calendar.monthrange(year,month)[1]))
        else:end=body.booked_at+timedelta(days=body.horizon_days)
        if body.observed_until>utcnow() or body.observed_until<end:
            raise HTTPException(422,"Repayment outcome has not completed its observation horizon")
        case=db.query(ReviewCase).filter_by(application_id=body.application_id,tenant_id=principal.tenant_id).first()
        if not case:raise HTTPException(404,"Application not found")
        responses=[case.original_response,case.current_response,*[e.resulting_response for e in db.query(ReviewEvent).filter_by(
            application_id=case.application_id,tenant_id=principal.tenant_id).all()]]
        from agents.decision_engine import parse_record
        booking=next((parse_record(r["decision_record"]) for r in responses if r["decision_record"]["decision_id"]==body.booking_decision_id),None)
        if not booking or booking.decision!="APPROVED" or booking.purpose!="LIVE_EVALUATION" or body.booked_at<booking.timestamp:
            raise HTTPException(409,"Supply the recorded live approval that authorized this booked loan")
        if booking.score_semantics=="DEFAULT_PROBABILITY":
            target=booking.outcome_definition
            if target is None or body.horizon_months!=target.horizon_months or body.dpd_threshold!=target.dpd_threshold:
                raise HTTPException(422,"Outcome definition differs from the recorded origination model's target")
        else:
            dep=db.query(MonitoringDeployment).filter_by(tenant_id=principal.tenant_id,product=case.application_data.get("loan_type"),
                model_version=booking.model_version,preprocessing_version=booking.preprocessing_version).first()
            if not dep:raise HTTPException(409,"Historical model target metadata is unavailable")
            profile=MonitorPolicy.model_validate(db.get(MonitoringBaseline,dep.baseline_id).policy)
            if body.horizon_days!=profile.outcome_horizon_days or body.horizon_months is not None or body.dpd_threshold!=profile.outcome_dpd_threshold:
                raise HTTPException(422,"Outcome definition differs from the historical monitoring target")
        if db.get(MonitoringOutcome,body.application_id):raise HTTPException(409,"Outcome is already recorded; do not silently replace historical labels")
        db.add(MonitoringOutcome(application_id=body.application_id,tenant_id=principal.tenant_id,booking_decision_id=body.booking_decision_id,
            defaulted=int(body.defaulted),booked_at=naive(body.booked_at),observed_until=naive(body.observed_until),
            horizon_days=(end-body.booked_at).days,horizon_months=body.horizon_months,dpd_threshold=body.dpd_threshold,
            source_ref=body.evidence_refs[0],actor=principal.user_id))
        return {"application_id":body.application_id,"status":"MATURED_OUTCOME_RECORDED","horizon_days":(end-body.booked_at).days,
            "horizon_months":body.horizon_months,"dpd_threshold":body.dpd_threshold}
    return execute(db,principal,body,"RECORD_OUTCOME",apply)
