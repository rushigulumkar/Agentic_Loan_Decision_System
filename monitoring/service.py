"""Durable tenant-scoped monitoring and transaction-fenced decision holds."""
import uuid
from datetime import datetime, timedelta, timezone
from sqlalchemy import or_
from monitoring.contracts import Baseline, MonitorPolicy, MonitorAssessment, Finding, NUMERIC, CATEGORICAL
from monitoring.metrics import group_values, numeric, evaluate_window
from rules.policy_evidence import digest, EvidenceResult, validate_result
from utils.db_utils import SessionLocal
from utils.review_models import (MonitoringBaseline, MonitoringDeployment, MonitoringObservation,
    MonitoringSubject, MonitoringReport, MonitoringAlert, MonitoringOutcome, ReviewCase, ReviewEvent)


def utcnow():
    return datetime.now(timezone.utc)


def naive(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def baseline_values(row):
    if digest({"artifact":row.artifact,"policy":row.policy})!=row.checksum:
        raise ValueError("Baseline integrity verification failed")
    baseline=Baseline.model_validate(row.artifact);policy=MonitorPolicy.model_validate(row.policy)
    if (baseline.rows<policy.minimum_reference or baseline.valid_until<=utcnow() or baseline.reference_end>utcnow()
        or {r.name for r in baseline.numeric}!=set(policy.numeric_features)
        or {r.name for r in baseline.categorical}!=set(policy.categorical_features)):
        raise ValueError("Baseline is stale, incomplete or differs from the reviewed monitoring profile")
    return baseline,policy


def deployment_for(db,tenant,product,model_version,preprocessing_version):
    return db.query(MonitoringDeployment).filter_by(tenant_id=tenant,product=product,
        model_version=model_version,preprocessing_version=preprocessing_version).first()


def alerts_for(db,dep):
    return db.query(MonitoringAlert).filter_by(tenant_id=dep.tenant_id,deployment_id=dep.id,status="OPEN").order_by(MonitoringAlert.id).all()


def feature_values(application,record=None):
    values={name:application.get(name) for name in (*NUMERIC,*CATEGORICAL)}
    if record and record.cashflow_assessment:
        cash=record.cashflow_assessment
        if cash.monthly_income_inr is not None:
            values.update(monthly_income_inr=cash.monthly_income_inr,
                existing_monthly_obligations_inr=cash.monthly_obligations_inr,
                essential_monthly_expenses_inr=cash.living_expenses_inr)
    if record and record.financial_metrics:
        values["foir_total_obligations_pct"]=record.financial_metrics.foir_total_obligations_pct
    return {k:(float(v) if numeric(v) else None) if k in NUMERIC else str(v)[:128] if v is not None else None for k,v in values.items()}


def observation(application,record,semantics=None):
    semantics=record.score_semantics
    p=record.model_probability;threshold=record.decision_threshold
    recommendation=None if p is None or threshold is None else p>=threshold if semantics=="APPROVAL_PROBABILITY" else p<=threshold
    return {"application_id":record.application_id,"decision_id":record.decision_id,
        "features":feature_values(application,record),"groups":group_values(application),
        "exposure_inr":float(application["requested_amount_inr"]) if numeric(application.get("requested_amount_inr")) else 0,
        "probability":p,"threshold":threshold,"recommendation":recommendation,"decision":record.decision,
        "decision_source":record.decision_source,"score_semantics":semantics,"defaulted":None}


def store_observation(db,tenant,application,response):
    from agents.decision_engine import parse_record
    record=parse_record(response["decision_record"])
    if record.purpose!="LIVE_EVALUATION":return
    if db.get(MonitoringObservation,record.decision_id):return
    payload=observation(application,record)
    subject=db.get(MonitoringSubject,record.application_id)
    previous=db.get(MonitoringObservation,subject.decision_id) if subject else None
    observed_at=naive(record.timestamp)
    if previous and previous.model_version==record.model_version and previous.preprocessing_version==record.preprocessing_version and all(
        previous.payload.get(k)==payload.get(k) for k in ("features","probability","threshold")):
        observed_at=previous.observed_at
    db.add(MonitoringObservation(decision_id=record.decision_id,tenant_id=tenant,application_id=record.application_id,
        product=application.get("loan_type","unknown"),model_version=record.model_version,
        preprocessing_version=record.preprocessing_version,observed_at=observed_at,payload=payload))
    if subject:
        if subject.tenant_id!=tenant:raise ValueError("Observation tenant mismatch")
        subject.decision_id=record.decision_id
    else:db.add(MonitoringSubject(application_id=record.application_id,tenant_id=tenant,decision_id=record.decision_id))
    db.flush()


def window_rows(db,dep,policy,candidate=None):
    cutoff=datetime.utcnow()-timedelta(days=policy.window_days)
    query=db.query(MonitoringObservation).join(MonitoringSubject,
        MonitoringSubject.decision_id==MonitoringObservation.decision_id).filter(
        MonitoringObservation.tenant_id==dep.tenant_id,MonitoringSubject.tenant_id==dep.tenant_id,
        MonitoringObservation.product==dep.product,MonitoringObservation.observed_at>=cutoff,
        or_((MonitoringObservation.model_version==dep.model_version)&(MonitoringObservation.preprocessing_version==dep.preprocessing_version),
            MonitoringObservation.model_version=="unavailable")).order_by(MonitoringObservation.observed_at.desc(),MonitoringObservation.decision_id).limit(policy.maximum_window)
    rows=[dict(row.payload) for row in query.all()]
    if candidate:
        rows=[r for r in rows if r["application_id"]!=candidate["application_id"]]
        rows=[candidate,*rows][:policy.maximum_window]
    outcomes={o.application_id:o for o in db.query(MonitoringOutcome).filter_by(tenant_id=dep.tenant_id).filter(
        (MonitoringOutcome.horizon_months==policy.outcome_horizon_months) if policy.outcome_horizon_months is not None else
            (MonitoringOutcome.horizon_days==policy.outcome_horizon_days)&MonitoringOutcome.horizon_months.is_(None),
        MonitoringOutcome.dpd_threshold==policy.outcome_dpd_threshold,
        MonitoringOutcome.application_id.in_([r["application_id"] for r in rows])).all()}
    bookings={o.decision_id:o for o in db.query(MonitoringObservation).filter(MonitoringObservation.tenant_id==dep.tenant_id,
        MonitoringObservation.decision_id.in_([o.booking_decision_id for o in outcomes.values()])).all()}
    for row in rows:
        outcome=outcomes.get(row["application_id"])
        if outcome:
            booking=bookings.get(outcome.booking_decision_id)
            # Never attach repayment labels to a later re-evaluation's changed
            # features/model, which would manufacture post-outcome performance.
            if booking and booking.model_version==dep.model_version and booking.preprocessing_version==dep.preprocessing_version and all(
                booking.payload.get(k)==row.get(k) for k in ("features","probability","threshold","score_semantics")):
                row["defaulted"]=outcome.defaulted
    return rows


def lock_deployment(db,dep,generation):
    changed=db.query(MonitoringDeployment).filter_by(id=dep.id,tenant_id=dep.tenant_id,generation=generation).update(
        {"generation":MonitoringDeployment.generation},synchronize_session=False)
    if changed!=1:raise ValueError("Monitoring control changed; re-evaluate")
    db.refresh(dep)


def policy_evidence(application,policy,expected=None):
    from agents.rag_agent import retrieve_feature_guidelines
    values={"MONITORING_LIMITS":policy.model_dump(mode="json")}
    raw=retrieve_feature_guidelines(application,rule_values=values)
    evidence=EvidenceResult.model_validate(raw["evidence_result"])
    validate_result(evidence,values)
    if (raw.get("retrieval_status")!="complete" or evidence.context.product!=application["loan_type"]
        or any(b.source_type!="LENDER_POLICY" for b in evidence.bindings if b.rule=="MONITORING_LIMITS")
        or expected and (evidence.snapshot_sha256!=expected.snapshot_sha256 or evidence.context!=expected.context)):
        raise ValueError("Monitoring requires applicable reviewed lender evidence in the same active policy snapshot")
    return evidence


def assess_monitoring(application,*,model_version,preprocessing_version,expected_evidence=None,score_semantics="DEFAULT_PROBABILITY",outcome_definition=None):
    """No subgroup membership is used for individual routing."""
    try:
        with SessionLocal() as db:
            dep=deployment_for(db,application["_tenant_id"],application["loan_type"],model_version,preprocessing_version)
            if not dep:raise ValueError("No version-matched approved monitoring baseline is active")
            row=db.query(MonitoringBaseline).filter_by(id=dep.baseline_id,tenant_id=dep.tenant_id).one()
            baseline,policy=baseline_values(row)
            if baseline.score_semantics!=score_semantics or baseline.outcome_definition!=outcome_definition:
                raise ValueError("Monitoring reference score meaning/outcome differs from the scored model")
            if score_semantics=="DEFAULT_PROBABILITY" and (policy.outcome_horizon_months!=outcome_definition.horizon_months
                    or policy.outcome_dpd_threshold!=outcome_definition.dpd_threshold):
                raise ValueError("Monitoring policy target differs from the model's default definition")
            evidence=policy_evidence(application,policy,expected_evidence)
            active=alerts_for(db,dep);findings=[]
            if active:findings.append(Finding(code="MONITORING_ACTIVE_ALERT",metric="cohort",message="Active model/product monitoring alerts require manual review for this cohort."))
            features=feature_values(application)
            if policy.review_out_of_range:
                for ref in baseline.numeric:
                    value=features.get(ref.name)
                    if not numeric(value) or not ref.minimum<=value<=ref.maximum:
                        findings.append(Finding(code="MONITORING_OUT_OF_REFERENCE",metric=ref.name,value=value,
                            message="An application feature is missing or outside the approved model reference range."))
            report=db.get(MonitoringReport,dep.latest_report_id) if dep.latest_report_id else None
            last=report.created_at if report else dep.activated_at
            if (datetime.utcnow()-last).total_seconds()>policy.maximum_report_age_hours*3600:
                findings.append(Finding(code="MONITORING_STALE",metric="report_age",message="Monitoring evidence is stale; refresh the cohort report and re-evaluate."))
            return MonitorAssessment(status="REVIEW_REQUIRED" if findings else "PASS",score_semantics=score_semantics,deployment_id=dep.id,
                generation=dep.generation,baseline_id=row.id,baseline_sha256=row.checksum,policy_version=policy.version,
                policy_evidence=evidence,report_id=dep.latest_report_id,active_alert_ids=tuple(a.id for a in active),findings=tuple(findings),
                coverage="MONITORED" if report and report.payload["status"]!="INSUFFICIENT_DATA" else "WARMING_UP")
    except (ValueError,KeyError,TypeError,OSError):
        return MonitorAssessment(status="REVIEW_REQUIRED",score_semantics=score_semantics,findings=(Finding(code="MONITORING_UNAVAILABLE",metric="configuration",
            message="Current version-matched monitoring baseline and reviewed lender controls are required."),))


def held_response(response,assessment,*,new_decision=True):
    """Create a new canonical snapshot, retaining the recorded model probability."""
    from agents.decision_engine import parse_record,DecisionCheck,finalize_decision,project_record
    from api.routes.evaluate import _normalize_to_schema
    from api.schemas import FinalDecisionResponse
    prior=parse_record(response["decision_record"])
    fields=prior.model_dump(exclude={"loan_eligible","decision_id","decision","reason_codes","reasons","checks","timestamp","human_review"})
    fields["decision_source"]="AUTOMATED";fields["monitoring_assessment"]=assessment
    if not new_decision:fields.update(decision_id=prior.decision_id,timestamp=prior.timestamp)
    app_id=fields.pop("application_id")
    checks=[c for c in prior.checks if c.name!="model_monitoring"]
    checks.append(DecisionCheck(name="model_monitoring",status="FAILED",code="MONITORING_REVIEW_REQUIRED",
        message="Model monitoring requires a loan officer's review; automated eligibility is paused."))
    record=finalize_decision(app_id,checks,**fields)
    return FinalDecisionResponse(**_normalize_to_schema(project_record(record,risk=response["risk_assessment"],compliance=response["compliance_result"]),app_id)).model_dump(mode="json")


def route_cases(db,dep,assessment,exclude_application_id=None):
    """Preserve original audits and append a monitoring intervention to unresolved cases."""
    from agents.decision_engine import parse_record
    cases=db.query(ReviewCase).filter(ReviewCase.tenant_id==dep.tenant_id,ReviewCase.status!="RESOLVED").all()
    for case in cases:
        if case.application_id==exclude_application_id:continue
        record=parse_record(case.current_response["decision_record"])
        if case.application_data.get("loan_type")!=dep.product or record.model_version!=dep.model_version or record.preprocessing_version!=dep.preprocessing_version:
            continue
        if record.monitoring_assessment and record.monitoring_assessment.active_alert_ids==assessment.active_alert_ids:
            continue
        response=held_response(case.current_response,assessment)
        before=case.version
        changed=db.query(ReviewCase).filter_by(application_id=case.application_id,tenant_id=dep.tenant_id,version=before).update(
            {"version":before+1,"status":"IN_REVIEW" if case.assignee else "OPEN","current_response":response,"updated_at":datetime.utcnow()},synchronize_session=False)
        if changed!=1:raise ValueError("Review case changed while routing monitoring alerts")
        db.add(ReviewEvent(id=uuid.uuid4().hex,tenant_id=dep.tenant_id,application_id=case.application_id,
            request_id="monitor:"+response["decision_record"]["decision_id"],request_hash=digest(response),actor="system:monitoring",
            actor_roles=["system"],action="MONITORING_HOLD",justification="Cohort monitoring alert requires a fresh controlled assessment.",
            reason_codes=[f.code for f in assessment.findings],evidence_refs=list(assessment.active_alert_ids),before_version=before,after_version=before+1,
            prior_decision_id=record.decision_id,resulting_response=response,application_data=case.application_data,
            result={"application_id":case.application_id,"version":before+1,"response":response}))
        store_observation(db,dep.tenant_id,case.application_data,response)


def run_monitoring(db,dep,*,candidate=None,expected_evidence=None,route=True):
    lock_deployment(db,dep,dep.generation)
    row=db.query(MonitoringBaseline).filter_by(id=dep.baseline_id,tenant_id=dep.tenant_id).one()
    baseline,policy=baseline_values(row)
    evidence=policy_evidence({"loan_type":dep.product},policy,expected_evidence)
    rows=window_rows(db,dep,policy,candidate)
    payload=evaluate_window(rows,baseline,policy)
    report_id=uuid.uuid4().hex
    payload.update(report_id=report_id,baseline_id=row.id,baseline_sha256=row.checksum,
        policy_version=policy.version,window_days=policy.window_days,window_limit=policy.maximum_window,
        observation_ids=[r["decision_id"] for r in rows],policy_evidence=evidence.model_dump(mode="json"))
    report=MonitoringReport(id=report_id,tenant_id=dep.tenant_id,deployment_id=dep.id,baseline_id=row.id,
        baseline_sha256=row.checksum,input_sha256=digest(rows),payload=payload)
    db.add(report)
    existing={(a.code,a.metric) for a in alerts_for(db,dep)}
    for finding in payload["findings"]:
        key=(finding["code"],finding["metric"])
        if finding["severity"]=="BLOCKING" and key not in existing:
            db.add(MonitoringAlert(id=uuid.uuid4().hex,tenant_id=dep.tenant_id,deployment_id=dep.id,report_id=report_id,
                code=key[0],metric=key[1],status="OPEN",finding=finding));existing.add(key)
    dep.latest_report_id=report_id;dep.generation+=1;db.flush()
    active=alerts_for(db,dep)
    if active and route:
        assessment=MonitorAssessment(status="REVIEW_REQUIRED",score_semantics=baseline.score_semantics,deployment_id=dep.id,generation=dep.generation,
            baseline_id=row.id,baseline_sha256=row.checksum,policy_version=policy.version,policy_evidence=evidence,report_id=report_id,
            active_alert_ids=tuple(a.id for a in active),coverage="MONITORED",findings=tuple(Finding.model_validate(a.finding) for a in active))
        route_cases(db,dep,assessment,candidate["application_id"] if candidate else None)
    return report


def fence_assessment(db,tenant,assessment):
    if assessment is None:return  # Historical records retain their original contract.
    if assessment.status!="PASS":raise ValueError("Resolve monitoring concerns and re-evaluate before approval")
    dep=db.query(MonitoringDeployment).filter_by(id=assessment.deployment_id,tenant_id=tenant).first()
    if not dep:raise ValueError("Monitoring deployment unavailable")
    lock_deployment(db,dep,assessment.generation)
    row=db.query(MonitoringBaseline).filter_by(id=dep.baseline_id,tenant_id=tenant).one()
    baseline,policy=baseline_values(row)
    if row.id!=assessment.baseline_id or row.checksum!=assessment.baseline_sha256 or alerts_for(db,dep):
        raise ValueError("Monitoring baseline or alerts changed")
    evidence=policy_evidence({"loan_type":dep.product},policy,assessment.policy_evidence)
    report=db.get(MonitoringReport,dep.latest_report_id) if dep.latest_report_id else None
    if (datetime.utcnow()-(report.created_at if report else dep.activated_at)).total_seconds()>policy.maximum_report_age_hours*3600:
        raise ValueError("Monitoring report is stale")
    return dep


def guard_response(db,tenant,application,response):
    """The same transaction writes alerts, review holds, telemetry and public audits."""
    from api.schemas import FinalDecisionResponse
    from agents.decision_engine import parse_record
    assessment=response.decision_record.monitoring_assessment
    if assessment is None:return response
    if assessment.status!="PASS":return response
    try:
        dep=fence_assessment(db,tenant,assessment)
    except (ValueError,KeyError,TypeError,OSError):
        failed=assessment.model_copy(update={"status":"REVIEW_REQUIRED","findings":(Finding(code="MONITORING_CHANGED",metric="control_generation",
            message="Monitoring controls, policy evidence or alerts changed during evaluation; re-evaluate under current controls."),)})
        return FinalDecisionResponse.model_validate(held_response(response.model_dump(mode="json"),failed,new_decision=False))

    row=db.get(MonitoringBaseline,dep.baseline_id);baseline,policy=baseline_values(row)
    candidate=observation(application,response.decision_record)
    rows=window_rows(db,dep,policy,candidate)
    previous=db.get(MonitoringReport,dep.latest_report_id) if dep.latest_report_id else None
    previous_ids=set(previous.payload.get("observation_ids",[])) if previous else set()
    added=sum(r["decision_id"] not in previous_ids for r in rows)
    if len(rows)>=policy.minimum_window and (previous is None or added>=policy.refresh_every):
        report=run_monitoring(db,dep,candidate=candidate,expected_evidence=assessment.policy_evidence)
        active=alerts_for(db,dep)
        updated=assessment.model_copy(update={"generation":dep.generation,"report_id":report.id,"coverage":"MONITORED",
            "status":"REVIEW_REQUIRED" if active else "PASS","active_alert_ids":tuple(a.id for a in active),
            "findings":tuple(Finding.model_validate(a.finding) for a in active)})
        if active:return FinalDecisionResponse.model_validate(held_response(response.model_dump(mode="json"),updated,new_decision=False))
        # Keep the model decision; only pin the newly committed monitoring report.
        from agents.decision_engine import project_record
        from api.routes.evaluate import _normalize_to_schema
        record=response.decision_record.model_copy(update={"monitoring_assessment":updated})
        return FinalDecisionResponse(**_normalize_to_schema(project_record(record,risk=response.risk_assessment.model_dump(),
            compliance=response.compliance_result.model_dump()),record.application_id))
    return response
