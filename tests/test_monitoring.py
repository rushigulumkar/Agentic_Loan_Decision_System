"""Synthetic-only monitoring numerics, governance, isolation and decision integration."""
import copy
import json
import uuid
from datetime import datetime,timedelta,timezone
from unittest.mock import Mock
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from api.app import app
from api.auth import authenticated_principal,Principal
from api.routes import evaluate as route
from agents import orchestrator as workflow,rag_agent
from agents.decision_engine import parse_record,render_explanations
from monitoring.contracts import MonitorPolicy,Baseline
from monitoring.metrics import build_baseline,evaluate_window,subgroup_metrics,psi,js
from monitoring import service
from rules.policy_evidence import EvidenceResult,Snapshot,Binding,retrieve,digest
from tests.policy_fixtures import guidelines
from tests.cashflow_fixtures import mock_cashflow
from utils.db_utils import SessionLocal,LoanDecisionLog
from utils.review_models import (MonitoringDeployment,MonitoringObservation,MonitoringSubject,MonitoringBaseline,
    MonitoringAlert,MonitoringReport,MonitoringEvent,MonitoringOutcome,ReviewCase,ReviewEvent)

REAL_ASSESS=service.assess_monitoring
REAL_GUARD=service.guard_response
REAL_FENCE=service.fence_assessment


def policy(**updates):
    return MonitorPolicy(version="synthetic-monitor-1",numeric_features=("bureau_score","monthly_income_inr"),
        categorical_features=("employment_type",),group_dimensions=("gender",),minimum_reference=20,
        minimum_window=20,minimum_group=5,minimum_outcomes=5,maximum_window=40,refresh_every=20,outcome_horizon_months=12,**updates)


def rows(n=40):
    return [{"application_id":str(i),"decision_id":"d-"+str(i),
        "features":{"bureau_score":[760,780,800,820][i%4],"monthly_income_inr":[90000,100000,110000,120000][i%4],
                    "employment_type":"salaried"},"groups":{"gender":"Female" if i%2 else "Male"},
        "probability":.1,"recommendation":True,"decision":"APPROVED","exposure_inr":100000,
        "score_semantics":"DEFAULT_PROBABILITY","defaulted":None} for i in range(n)]


def baseline(profile=None,data=None):
    now=datetime.now(timezone.utc)
    return build_baseline(data or rows(),profile or policy(),version="reference-"+uuid.uuid4().hex,product="personal",
        model_version="sha256:monitor-fixture-model",preprocessing_version="sha256:monitor-fixture-prep",
        score_semantics="DEFAULT_PROBABILITY",outcome_definition=__import__("tests.pd_fixtures",fromlist=["outcome"]).outcome(),source_ref="urn:synthetic-fixture:validated-reference",data_sha256="a"*64,
        reference_start=now-timedelta(days=90),reference_end=now-timedelta(days=30),valid_until=now+timedelta(days=30))


def command(**extras):
    return {"request_id":uuid.uuid4().hex,"justification":"Reviewed synthetic monitoring evidence and control scope.",
        "evidence_refs":["fixture:evidence-1"],**extras}


def test_fixed_bins_stable_data_and_distributions():
    report=evaluate_window(rows(),baseline(),policy())
    assert report["status"]=="MEASURED" and not report["findings"]
    assert report["prediction_psi"]==pytest.approx(0)
    assert psi([0,10,20],[0,10,20])==pytest.approx(0)
    assert js([20,0],[0,20])>.7
    json.dumps(report,allow_nan=False)


def test_shift_missingness_unknown_category_and_prediction_drift():
    current=rows()
    for row in current:
        row["features"].update(monthly_income_inr=None,bureau_score=400,employment_type="unseen-category")
        row["probability"]=.9
    report=evaluate_window(current,baseline(),policy())
    codes={f["code"] for f in report["findings"]}
    assert {"DATA_DRIFT","MISSINGNESS_DRIFT","CATEGORY_DRIFT","PREDICTION_DRIFT"}<=codes
    assert report["status"]=="CONCERN"


def test_small_samples_and_absent_outcomes_are_not_claimed_fair():
    report=evaluate_window(rows(3),baseline(),policy())
    assert report["status"]=="INSUFFICIENT_DATA" and report["drift_status"]=="INSUFFICIENT_SCORED_DATA"
    assert report["fairness"]["gender"]["status"]=="INSUFFICIENT_COMPARABLE_GROUPS"
    assert all(g["status"]=="INSUFFICIENT_DATA" for g in report["fairness"]["gender"]["groups"])
    mature=evaluate_window(rows(),baseline(),policy())["fairness"]["gender"]["groups"]
    assert all(g["approved_bad_rate"] is None and g["brier_score"] is None for g in mature)


def test_pre_review_disparity_is_not_erased_by_cohort_holds():
    current=rows()
    for row in current:
        row["recommendation"]=row["groups"]["gender"]=="Male"
        row["decision"]="REVIEW_REQUIRED"
    report=evaluate_window(current,baseline(),policy())
    assert "SUBGROUP_MODEL_DISPARITY" in {f["code"] for f in report["findings"]}
    assert report["fairness"]["gender"]["approval_ratio"] is None


def test_outcome_denominators_and_score_semantics():
    current=rows()
    for i,row in enumerate(current):
        row["defaulted"]=i%3==0
        row["recommendation"]=i%4!=0
    for row in current:row["score_semantics"]="APPROVAL_PROBABILITY"
    report=subgroup_metrics(current,["gender"],5,5)["gender"]
    for group in report["groups"]:
        assert group["matured_scored_rows"]==20
        assert group["brier_score"] is None  # approval-label score is not a PD
        assert group["approval_interval"]["upper"]<=1
    for row in current:row["score_semantics"]="DEFAULT_PROBABILITY"
    assert all(g["brier_score"] is not None for g in subgroup_metrics(current,["gender"],5,5)["gender"]["groups"])


def test_baseline_contract_rejects_protected_features_wrong_counts_and_future_scope():
    raw=baseline().model_dump(mode="json")
    raw["numeric"][0]["name"]="gender"
    with pytest.raises(ValidationError):Baseline.model_validate(raw)
    raw=baseline().model_dump(mode="json");raw["prediction_counts"][0]+=1
    with pytest.raises(ValidationError):Baseline.model_validate(raw)
    with pytest.raises(ValidationError):MonitorPolicy(version="bad",numeric_features=("gender",))
    with pytest.raises(ValidationError):MonitorPolicy(version="bad",numeric_features=("age_years",))


@pytest.fixture
def monitored(monkeypatch,tmp_path):
    tenant="monitor-test-"+uuid.uuid4().hex
    app.dependency_overrides[authenticated_principal]=lambda:Principal("test-monitor",tenant,("integrator","reviewer","supervisor","auditor"))
    profile=policy();reference=baseline(profile)
    core=EvidenceResult.model_validate(guidelines()["evidence_result"])
    binding=Binding(binding_id="monitor-fixture",rule="MONITORING_LIMITS",product="personal",source_type="LENDER_POLICY",
        value_sha256=digest(profile.model_dump(mode="json")),evidence_ids=(core.citations[0].evidence_id,),review_status="APPROVED",
        reviewed_by="fixture",reviewed_on=core.context.as_of)
    snap=Snapshot(citations=core.citations,bindings=(*core.bindings,binding));checksum=digest(snap.model_dump(mode="json"))
    all_evidence=retrieve(snap,checksum,core.context,{})
    path=tmp_path/"monitoring-fixture-policy.json"
    path.write_text(json.dumps({"snapshot":snap.model_dump(mode="json"),"snapshot_sha256":checksum}),encoding="utf-8")
    monkeypatch.setenv("POLICY_SNAPSHOT_PATH",str(path))
    def lookup(data,**kwargs):
        evidence=retrieve(snap,checksum,core.context,kwargs.get("rule_values",{}))
        return {"retrieval_status":"incomplete" if evidence.unresolved else "complete","evidence_result":evidence.model_dump(mode="json"),"feature_guidelines":{}}
    monkeypatch.setattr(rag_agent,"retrieve_feature_guidelines",lookup);monkeypatch.setattr(workflow,"retrieve_feature_guidelines",lookup)
    mock_cashflow(monkeypatch,workflow,all_evidence)
    from tests.pd_fixtures import mock_pd_serving
    mock_pd_serving(monkeypatch,workflow,all_evidence,model_version=reference.model_version,preprocessing_version=reference.preprocessing_version)
    monkeypatch.setattr(workflow,"assess_monitoring",REAL_ASSESS)
    monkeypatch.setattr(service,"guard_response",REAL_GUARD)
    monkeypatch.setattr(service,"fence_assessment",REAL_FENCE)
    monkeypatch.setattr(workflow,"check_rbi_compliance",lambda *a,**k:{"evaluation_status":"complete","is_compliant":True,
        "compliance_score":1,"hard_violations":[],"hard_warnings":[],"soft_violations":[],"explanation":"Synthetic fixture",
        "loan_type":"personal","rules_applied":[],"rag_guidelines_used":[]})
    monkeypatch.setattr(workflow,"preprocess_application",lambda data,*args:(np.zeros((1,8)),reference.preprocessing_version))
    prediction=Mock(return_value=(.1,Mock(),reference.model_version))
    monkeypatch.setattr(workflow,"predict_application",prediction)
    from agents import xai_agent
    monkeypatch.setattr(xai_agent,"explain_decision",lambda record,*args:render_explanations(record))
    monkeypatch.setattr(route,"_get_orchestrator",workflow.LoanDecisionOrchestrator)
    client=TestClient(app)
    request=command(baseline=reference.model_dump(mode="json"),policy=profile.model_dump(mode="json"))
    response=client.post("/api/v1/monitoring/baselines",json=request)
    assert response.status_code==200,response.text
    assert client.post("/api/v1/monitoring/baselines",json=request).json()==response.json()
    activated=client.post("/api/v1/monitoring/deployments/activate",json=command(baseline_id=response.json()["baseline_id"],expected_generation=0))
    assert activated.status_code==200,activated.text
    def apply(index=1,**changes):
        row=rows(40)[index%40]
        data={"loan_type":"personal","age_years":35,"bureau_score":row["features"]["bureau_score"],
            "monthly_income_inr":row["features"]["monthly_income_inr"],"existing_monthly_obligations_inr":10000,
            "essential_monthly_expenses_inr":20000,"requested_amount_inr":300000,"tenure_months":36,
            "interest_rate_annual_pct":12,"pep_flag":False,"kfs_provided":True,"ovd_provided":True,
            "ovd_type":"PAN","kyc_mode":"Offline","gender":row["groups"]["gender"],"employment_type":"salaried",**changes}
        result=client.post("/api/v1/evaluate",json=data)
        assert result.status_code==200,result.text
        return result.json(),data
    return client,tenant,profile,reference,prediction,apply


def test_real_gate_and_atomic_telemetry_deduplicate_applications(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    public,data=apply();identifier=public["decision_record"]["application_id"]
    assert public["decision"]=="APPROVED",public
    assert public["decision_record"]["monitoring_assessment"]["coverage"]=="WARMING_UP"
    with SessionLocal() as db:
        audit=db.query(LoanDecisionLog).filter_by(application_id=identifier).one()
        assert audit.raw_response==public
        assert db.query(MonitoringObservation).filter_by(application_id=identifier).count()==1
        assert db.get(MonitoringSubject,identifier).decision_id==public["decision_record"]["decision_id"]
    key=uuid.uuid4().hex
    a=client.post("/api/v1/evaluate",json=data,headers={"Idempotency-Key":key})
    assert client.post("/api/v1/evaluate",json=data,headers={"Idempotency-Key":key}).json()==a.json()
    assert pred.call_count==2


def test_cohort_alert_holds_both_groups_and_routes_existing_cases_without_rewriting_audits(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    original,_=apply(0)
    for i in range(1,20):
        pred.return_value=(.8 if i%2 else .1,Mock(),ref.model_version)
        apply(i)
    summary=client.get("/api/v1/monitoring").json()["deployments"][0]
    assert summary["active_alerts"]
    assert "SUBGROUP_MODEL_DISPARITY" in {a["code"] for a in summary["active_alerts"]}
    identifier=original["decision_record"]["application_id"]
    detail=client.get("/api/v1/review-cases/"+identifier).json()
    assert detail["status"]=="OPEN" and detail["response"]["decision"]=="REVIEW_REQUIRED"
    assert detail["original_response"]==original and detail["events"][-1]["action"]=="MONITORING_HOLD"
    assert detail["response"]["default_probability"]==.1
    for gender in ("Male","Female"):
        pred.return_value=(.1,Mock(),ref.model_version)
        public,_=apply(gender=gender)
        assert public["decision"]=="REVIEW_REQUIRED"
        assert "MONITORING_ACTIVE_ALERT" in public["decision_record"]["reason_codes"]
    with SessionLocal() as db:
        assert db.query(LoanDecisionLog).filter_by(application_id=identifier).one().raw_response==original
        assert db.query(MonitoringSubject).filter_by(tenant_id=tenant).count()==22


def test_out_of_range_case_is_reviewed_without_penalizing_subgroup(monitored):
    *_,apply=monitored
    public,_=apply(monthly_income_inr=150000)
    assert public["decision"]=="REVIEW_REQUIRED" and "MONITORING_OUT_OF_REFERENCE" in public["decision_record"]["reason_codes"]


def test_baseline_drift_during_inference_cannot_commit_an_approval(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    def changed(*args):
        with SessionLocal() as db:
            dep=db.query(MonitoringDeployment).filter_by(tenant_id=tenant).one()
            dep.generation+=1;db.commit()
        return .9,Mock(),ref.model_version
    # Prediction precedes the inference monitoring read, so change at the later commit boundary.
    original=service.fence_assessment
    called=False
    def change_before_fence(db,tenant_id,assessment):
        nonlocal called
        if not called:
            called=True
            with SessionLocal() as other:
                other.query(MonitoringDeployment).filter_by(tenant_id=tenant).update({"generation":MonitoringDeployment.generation+1});other.commit()
        return original(db,tenant_id,assessment)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service,"fence_assessment",change_before_fence)
        public,_=apply()
    assert public["decision"]=="REVIEW_REQUIRED" and "MONITORING_CHANGED" in public["decision_record"]["reason_codes"]


def test_missing_and_tampered_baselines_fail_closed(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    with SessionLocal() as db:
        row=db.query(MonitoringBaseline).filter_by(tenant_id=tenant).one()
        row.policy={**row.policy,"psi_limit":100};db.commit()
    public,_=apply()
    assert public["decision"]=="REVIEW_REQUIRED" and "MONITORING_UNAVAILABLE" in public["decision_record"]["reason_codes"]


def test_clean_small_window_cannot_resolve_alert_and_roles_are_enforced(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    dep=client.get("/api/v1/monitoring").json()["deployments"][0]
    with SessionLocal() as db:
        alert=MonitoringAlert(id=uuid.uuid4().hex,tenant_id=tenant,deployment_id=dep["deployment_id"],report_id="fixture-report",
            code="DATA_DRIFT",metric="bureau_score",status="OPEN",finding={"code":"DATA_DRIFT","metric":"bureau_score","message":"Synthetic concern","severity":"BLOCKING"})
        db.add(alert);db.commit();alert_id=alert.id
    run=client.post("/api/v1/monitoring/runs",json=command(deployment_id=dep["deployment_id"],expected_generation=dep["generation"]))
    assert run.status_code==200,run.text
    assert run.json()["report"]["status"]=="INSUFFICIENT_DATA"
    body=command(deployment_id=dep["deployment_id"],expected_generation=run.json()["generation"],clean_report_id=run.json()["report"]["report_id"])
    assert client.post(f"/api/v1/monitoring/alerts/{alert_id}/resolve",json=body).status_code==409
    app.dependency_overrides[authenticated_principal]=lambda:Principal("auditor",tenant,("auditor",))
    assert client.get("/api/v1/monitoring").status_code==200
    assert client.post("/api/v1/monitoring/runs",json=command(deployment_id=dep["deployment_id"],expected_generation=1)).status_code==403
    assert client.post(f"/api/v1/monitoring/alerts/{alert_id}/resolve",json=body).status_code==403
    app.dependency_overrides[authenticated_principal]=lambda:Principal("other","other-tenant",("integrator","supervisor"))
    assert not client.get("/api/v1/monitoring/alerts").json()["alerts"]
    assert client.post("/api/v1/monitoring/runs",json=command(deployment_id=dep["deployment_id"],expected_generation=1)).status_code==404


def test_outcome_import_rejects_unknown_rejected_and_unmatured_loans(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    public,_=apply()
    now=datetime.now(timezone.utc)
    body=command(application_id=public["decision_record"]["application_id"],booking_decision_id=public["decision_record"]["decision_id"],
        defaulted=False,booked_at=now.isoformat(),observed_until=now.isoformat(),horizon_days=365)
    assert client.post("/api/v1/monitoring/outcomes",json=body).status_code==422
    # No manufactured zero/default label is written for an unmatured case.
    with SessionLocal() as db:assert not db.get(MonitoringOutcome,body["application_id"])


def test_new_record_cannot_omit_or_forge_monitoring(monitored):
    *_,apply=monitored
    public,_=apply()
    raw=copy.deepcopy(public["decision_record"])
    raw["monitoring_assessment"]=None
    with pytest.raises(ValidationError):parse_record(raw)
    raw=copy.deepcopy(public["decision_record"]);raw["monitoring_assessment"]["active_alert_ids"]=["alert"]
    with pytest.raises(ValidationError):parse_record(raw)


def test_baseline_cli_is_reproducible_and_never_overwrites(tmp_path):
    import pandas as pd
    from pipeline.monitoring_baseline import main
    profile=policy();data=rows();frame=pd.DataFrame([{**r["features"],"probability":r["probability"]} for r in data])
    source=tmp_path/"reference.csv";frame.to_csv(source,index=False)
    config=tmp_path/"profile.json";config.write_text(profile.model_dump_json(),encoding="utf-8")
    output=tmp_path/"baseline.json"
    args=["--data",str(source),"--policy",str(config),"--output",str(output),"--version","fixture-cli", "--product","personal",
        "--model-version","sha256:fixture-model","--preprocessing-version","sha256:fixture-prep","--source-ref","fixture:reference",
        "--reference-start","2025-01-01T00:00:00Z","--reference-end","2025-06-01T00:00:00Z","--valid-until","2027-01-01T00:00:00Z",
        "--score-semantics","APPROVAL_PROBABILITY"]
    main(args)
    document=json.loads(output.read_text());reference=Baseline.model_validate(document["baseline"])
    assert reference.rows==40 and document["deployment_status"]=="STAGED_NOT_ACTIVATED"
    with pytest.raises(FileExistsError):main(args)
    assert json.loads(output.read_text())==document


def test_clean_supported_report_can_resolve_alert_with_audited_supervisor_action(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    for i in range(20):apply(i)
    deployment=client.get("/api/v1/monitoring").json()["deployments"][0]
    assert deployment["latest_report"]["status"]=="MEASURED"
    identifier=uuid.uuid4().hex
    with SessionLocal() as db:
        db.add(MonitoringAlert(id=identifier,tenant_id=tenant,deployment_id=deployment["deployment_id"],report_id="fixture-previous-report",
            code="DATA_DRIFT",metric="bureau_score",status="OPEN",finding={"code":"DATA_DRIFT","metric":"bureau_score","message":"Prior synthetic incident","severity":"BLOCKING"}))
        db.commit()
    body=command(deployment_id=deployment["deployment_id"],expected_generation=deployment["generation"],clean_report_id=deployment["latest_report"]["report_id"])
    result=client.post(f"/api/v1/monitoring/alerts/{identifier}/resolve",json=body)
    assert result.status_code==200,result.text
    assert result.json()["alert"]["status"]=="RESOLVED" and result.json()["requires_reevaluation"]
    assert client.post(f"/api/v1/monitoring/alerts/{identifier}/resolve",json=body).json()==result.json()
    events=client.get("/api/v1/monitoring/events").json()["events"]
    assert events[0]["actor"]=="test-monitor" and events[0]["justification"]==body["justification"]


def test_monitoring_transaction_rolls_back_alerts_and_case_holds_if_audit_fails(monitored,monkeypatch):
    client,tenant,profile,ref,pred,apply=monitored
    first,_=apply(0)
    for i in range(1,19):
        pred.return_value=(.8 if i%2 else .1,Mock(),ref.model_version)
        apply(i)
    pred.return_value=(.8,Mock(),ref.model_version)
    monkeypatch.setattr(route,"log_decision",Mock(side_effect=RuntimeError("Synthetic audit outage")))
    response=client.post("/api/v1/evaluate",json={"loan_type":"personal","age_years":35,"bureau_score":780,
        "monthly_income_inr":100000,"requested_amount_inr":300000,"tenure_months":36,"interest_rate_annual_pct":12,
        "existing_monthly_obligations_inr":10000,"pep_flag":False,"kfs_provided":True,"ovd_provided":True,
        "ovd_type":"PAN","kyc_mode":"Offline","gender":"Female","employment_type":"salaried"})
    assert response.status_code==503
    with SessionLocal() as db:
        assert db.query(MonitoringAlert).filter_by(tenant_id=tenant).count()==0
        assert db.query(MonitoringReport).filter_by(tenant_id=tenant).count()==0
        case=db.get(ReviewCase,first["decision_record"]["application_id"])
        assert case.version==1 and case.current_response==first


def test_human_approval_cannot_bypass_new_monitoring_alert(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    public,_=apply();identifier=public["decision_record"]["application_id"]
    claim=command(expected_version=1,action="CLAIM",reason_codes=["EVIDENCE_REVIEWED"])
    assert client.post(f"/api/v1/review-cases/{identifier}/actions",json=claim).status_code==200
    with SessionLocal() as db:
        dep=db.query(MonitoringDeployment).filter_by(tenant_id=tenant).one()
        dep.generation+=1
        db.add(MonitoringAlert(id=uuid.uuid4().hex,tenant_id=tenant,deployment_id=dep.id,report_id="fixture-incident",
            code="PREDICTION_DRIFT",metric="score_probability",status="OPEN",finding={"code":"PREDICTION_DRIFT","metric":"score_probability","message":"New cohort concern","severity":"BLOCKING"}))
        db.commit()
    accept=command(expected_version=2,action="ACCEPT",reason_codes=["EVIDENCE_REVIEWED"])
    assert client.post(f"/api/v1/review-cases/{identifier}/actions",json=accept).status_code==409


def test_report_failure_rolls_back_instead_of_committing_partial_controls(monitored,monkeypatch):
    client,tenant,profile,ref,pred,apply=monitored
    for i in range(19):apply(i)
    original=service.route_cases
    def interrupted(*args,**kwargs):raise ValueError("Synthetic routing conflict")
    monkeypatch.setattr(service,"route_cases",interrupted)
    # The twentieth new record triggers a prediction-shift alert. A routing conflict
    # must abort the entire audit/control transaction rather than store a partial report.
    pred.return_value=(.1,Mock(),ref.model_version)
    original_psi=service.evaluate_window
    def concern(*args,**kwargs):
        result=original_psi(*args,**kwargs)
        result["findings"].append({"code":"DATA_DRIFT","metric":"fixture","message":"Synthetic concern","severity":"BLOCKING","value":1,"threshold":.25})
        result["status"]="CONCERN";return result
    monkeypatch.setattr(service,"evaluate_window",concern)
    response=client.post("/api/v1/evaluate",json={"loan_type":"personal","age_years":35,"bureau_score":780,"monthly_income_inr":100000,
        "requested_amount_inr":300000,"tenure_months":36,"interest_rate_annual_pct":12,"existing_monthly_obligations_inr":10000,
        "pep_flag":False,"kfs_provided":True,"ovd_provided":True,"ovd_type":"PAN","kyc_mode":"Offline","gender":"Female","employment_type":"salaried"})
    assert response.status_code==503
    with SessionLocal() as db:
        assert not db.query(MonitoringReport).filter_by(tenant_id=tenant).count()
        assert not db.query(MonitoringAlert).filter_by(tenant_id=tenant).count()


def test_production_app_exposes_pages_but_no_synthetic_bypass():
    client=TestClient(app)
    assert client.get("/demo/session").status_code==404
    assert client.post("/demo/cohort/shift").status_code==404
    for page,script in (("/apply/","/apply/apply.js"),("/manager/","/manager/manager.js")):
        assert client.get(page).status_code==200
        text=client.get(script).text
        assert "localStorage" not in text and "sessionStorage" not in text and "CASHFLOW_PROVIDER_KEYS" not in text


def test_stale_monitoring_cannot_produce_an_automated_decision(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    with SessionLocal() as db:
        db.query(MonitoringDeployment).filter_by(tenant_id=tenant).update({"activated_at":datetime.utcnow()-timedelta(hours=48)})
        db.commit()
    public,_=apply()
    assert public["decision"]=="REVIEW_REQUIRED" and "MONITORING_STALE" in public["decision_record"]["reason_codes"]


def test_matured_label_cannot_be_reused_for_changed_post_origination_features(monitored):
    client,tenant,profile,ref,pred,apply=monitored
    public,_=apply();identifier=public["decision_record"]["application_id"];decision_id=public["decision_record"]["decision_id"]
    with SessionLocal() as db:
        db.add(MonitoringOutcome(application_id=identifier,tenant_id=tenant,booking_decision_id=decision_id,defaulted=1,
            booked_at=datetime.utcnow()-timedelta(days=400),observed_until=datetime.utcnow(),horizon_days=365,horizon_months=12,dpd_threshold=90,
            source_ref="synthetic:matured-origination-fixture",actor="fixture"));db.commit()
        dep=db.query(MonitoringDeployment).filter_by(tenant_id=tenant).one()
        assert service.window_rows(db,dep,profile)[0]["defaulted"]==1
        source=db.get(MonitoringObservation,decision_id);payload=copy.deepcopy(source.payload)
        payload["features"]["monthly_income_inr"]+=1000
        changed_id="DEC-"+uuid.uuid4().hex;payload["decision_id"]=changed_id
        db.add(MonitoringObservation(decision_id=changed_id,tenant_id=tenant,application_id=identifier,product="personal",
            model_version=ref.model_version,preprocessing_version=ref.preprocessing_version,observed_at=datetime.utcnow(),payload=payload))
        db.get(MonitoringSubject,identifier).decision_id=changed_id;db.commit()
        assert service.window_rows(db,dep,profile)[0]["defaulted"] is None
