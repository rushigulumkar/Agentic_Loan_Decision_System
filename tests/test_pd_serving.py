"""Real fitted/calibrated pipeline, synthetic outcomes; no real lending-performance claim."""
import copy
import json
import uuid
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest.mock import Mock
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from api.app import app
from api.auth import Principal,authenticated_principal
from api.routes import evaluate as route
from agents import orchestrator as workflow,rag_agent
from agents.cashflow import Limits,Statement,provider_signature
from agents.decision_engine import ROOT,parse_record,finalize_decision,DecisionCheck,REQUIRED_CHECKS
from monitoring.contracts import MonitorPolicy
from monitoring.metrics import build_baseline
from monitoring.service import observation
from pipeline.synthetic_pd import build_demo_release
from serving import service as pd_service
from serving.service import read_release,load_serving_model
from api.routes.models import pd_policy_values
from api.routes.cashflow import Grant
from rules.policy_evidence import Binding,Snapshot,EvidenceResult,retrieve,digest
from tests.policy_fixtures import guidelines
from tests.test_cashflow import statement
from utils.db_utils import SessionLocal,LoanDecisionLog
from utils.review_models import PDDeployment,PDDeploymentEvent,ReviewCase,MonitoringObservation

REAL_LOAD=workflow.load_serving_model
REAL_PREP=workflow.preprocess_application
REAL_PREDICT=workflow.predict_application
KEY="synthetic-pd-provider-secret-1234567890abcdef"


@pytest.fixture(scope="session")
def calibrated_release(tmp_path_factory):
    root=tmp_path_factory.mktemp("pd-releases")
    release,checksum,data,report=build_demo_release(root/"training",registry=root/"registry")
    return root/"registry",release,checksum,data,report


def command(**extras):
    return {"request_id":uuid.uuid4().hex,"justification":"Reviewed calibrated synthetic PD evidence for this isolated test.",
        "evidence_ref":"urn:synthetic-pd:validation",**extras}


@pytest.fixture
def pd_app(calibrated_release,monkeypatch,tmp_path):
    root,release,checksum,data,report=calibrated_release
    monkeypatch.setenv("PD_RELEASE_ROOT",str(root))
    monkeypatch.setenv("CASHFLOW_PROVIDER_KEYS",json.dumps({"fixture-bank":KEY}))
    monkeypatch.setitem(app.state._state,"data_mode","SYNTHETIC_DEMO")
    tenant="pd-test-"+uuid.uuid4().hex
    app.dependency_overrides[authenticated_principal]=lambda:Principal("pd-operator",tenant,("integrator","reviewer","supervisor","auditor"))
    profile=MonitorPolicy(version="pd-fixture-1",numeric_features=tuple(f["name"] for f in release.feature_specs),
        minimum_reference=20,minimum_window=20,minimum_group=5,
        minimum_outcomes=5,maximum_window=100,outcome_horizon_months=12,categorical_features=(),group_dimensions=("gender",))
    values={"BUREAU_MIN":720,"FOIR_MAX":.5,"AML_PEP_POLICY":{"pep_requires":"decline","action_if_unresolved":"decline"},
        "CASHFLOW_LIMITS":Limits.model_validate_json((ROOT/"rules/cashflow_policy.json").read_text()).model_dump(mode="json"),
        "MONITORING_LIMITS":profile.model_dump(mode="json"),**pd_policy_values(release,checksum)}
    core=EvidenceResult.model_validate(guidelines()["evidence_result"])
    bindings=tuple(Binding(binding_id="pd-fixture-"+name,rule=name,product="personal",source_type="LENDER_POLICY",
        value_sha256=digest(value),evidence_ids=(core.citations[0].evidence_id,),review_status="APPROVED",reviewed_by="fixture",
        reviewed_on=core.context.as_of) for name,value in values.items())
    snapshot=Snapshot(citations=core.citations,bindings=bindings);snapshot_hash=digest(snapshot.model_dump(mode="json"))
    path=tmp_path/"pd-policy.json";path.write_text(json.dumps({"snapshot":snapshot.model_dump(mode="json"),"snapshot_sha256":snapshot_hash}),encoding="utf-8")
    monkeypatch.setenv("POLICY_SNAPSHOT_PATH",str(path))
    def lookup(application,**kwargs):
        ev=retrieve(snapshot,snapshot_hash,core.context,kwargs.get("rule_values",{}))
        return {"retrieval_status":"incomplete" if ev.unresolved else "complete","evidence_result":ev.model_dump(mode="json"),"feature_guidelines":{}}
    monkeypatch.setattr(workflow,"retrieve_feature_guidelines",lookup);monkeypatch.setattr(rag_agent,"retrieve_feature_guidelines",lookup)
    monkeypatch.setattr(workflow,"check_rbi_compliance",lambda *a,**k:{"evaluation_status":"complete","is_compliant":True,
        "compliance_score":1,"hard_violations":[],"hard_warnings":[],"soft_violations":[],"explanation":"Synthetic soft-policy fixture",
        "loan_type":"personal","rules_applied":[],"rag_guidelines_used":[]})
    monkeypatch.setattr(route,"_get_orchestrator",lambda:workflow.LoanDecisionOrchestrator(data_mode="SYNTHETIC_DEMO"))
    client=TestClient(app)
    activation=command(release_id=release.release_id,expected_generation=0)
    response=client.post("/api/v1/models/pd/activate",json=activation)
    assert response.status_code==200,response.text
    assert client.post("/api/v1/models/pd/activate",json=activation).json()==response.json()
    release_meta,_,bundle=read_release(release.release_id,data_mode="SYNTHETIC_DEMO")
    frame=pd.read_csv(data);frame=frame[frame.application_date.str.startswith("2020-")].iloc[:100]
    probabilities=bundle.predict_default_probability(frame)
    reference_rows=[{"features":{k:float(row[k]) for k in profile.numeric_features},"probability":float(probabilities[i])}
        for i,(_,row) in enumerate(frame.iterrows())]
    now=datetime.now(timezone.utc)
    baseline=build_baseline(reference_rows,profile,version="pd-reference-"+uuid.uuid4().hex,product="personal",
        model_version="sha256:"+release.artifact_sha256,preprocessing_version=release.preprocessing_version,
        score_semantics="DEFAULT_PROBABILITY",outcome_definition=release.outcome_definition,source_ref="urn:synthetic-pd:reference",
        data_sha256=digest(reference_rows),reference_start=now-timedelta(days=90),reference_end=now-timedelta(days=30),valid_until=now+timedelta(days=10))
    registered=client.post("/api/v1/monitoring/baselines",json={"request_id":uuid.uuid4().hex,"justification":"Reviewed version-matched synthetic PD monitoring reference.",
        "evidence_refs":["fixture:reference"],"baseline":baseline.model_dump(mode="json"),"policy":profile.model_dump(mode="json")})
    assert registered.status_code==200,registered.text
    activated=client.post("/api/v1/monitoring/deployments/activate",json={"request_id":uuid.uuid4().hex,"justification":"Activate matching default-risk monitoring controls.",
        "evidence_refs":["fixture:reference"],"baseline_id":registered.json()["baseline_id"],"expected_generation":0})
    assert activated.status_code==200,activated.text
    def prepare(**updates):
        doc=statement(datetime.now(timezone.utc),tenant_id=tenant,subject_id="borrower-"+uuid.uuid4().hex)
        receipt=Grant(request_id=uuid.uuid4().hex,tenant_id=tenant,subject_id=doc.subject_id,provider_id=doc.provider_id,
            purpose="CREDIT_UNDERWRITING",consent_evidence_ref="fixture:consent",account_refs=list(doc.account_refs),
            data_start=datetime.combine(doc.coverage_start,datetime.min.time(),timezone.utc),
            data_end=datetime.combine(doc.coverage_end,datetime.min.time(),timezone.utc),expires_at=datetime.now(timezone.utc)+timedelta(days=1))
        consent=client.post("/api/v1/cashflow/consents",json=receipt.model_dump(mode="json"),headers={"X-Consent-Signature":provider_signature(receipt,KEY)})
        assert consent.status_code==200,consent.text
        doc=doc.model_copy(update={"consent_id":consent.json()["consent_id"],"fetched_at":datetime.now(timezone.utc)})
        proof=client.post("/api/v1/cashflow/statements",json=doc.model_dump(mode="json"),headers={"X-Provider-Signature":provider_signature(doc,KEY)})
        assert proof.status_code==200,proof.text
        return {"loan_type":"personal","age_years":35,"bureau_score":780,"monthly_income_inr":100000,"existing_monthly_obligations_inr":10000,
            "essential_monthly_expenses_inr":30000,"requested_amount_inr":300000,"tenure_months":36,"interest_rate_annual_pct":12,
            "pep_flag":False,"kfs_provided":True,"ovd_provided":True,"ovd_type":"PAN","kyc_mode":"Offline","gender":"Female",
            "borrower_subject_id":doc.subject_id,"cashflow_evidence_id":proof.json()["evidence_id"],**updates}
    return client,tenant,release,bundle,prepare


def test_real_calibration_is_served_once_with_correct_semantics_and_audit(pd_app):
    client,tenant,release,bundle,prepare=pd_app
    data=prepare();response=client.post("/api/v1/evaluate",json=data)
    assert response.status_code==200,response.text
    public=response.json();record=parse_record(public["decision_record"])
    assert record.decision=="APPROVED",public
    normalized,_,issues=workflow.normalize_evidence(data,["personal"])
    expected=float(bundle.predict_default_probability(pd.DataFrame([normalized]))[0])
    assert record.default_probability==pytest.approx(expected)
    assert abs(float(bundle.raw_default_probability(pd.DataFrame([normalized]))[0])-expected)>1e-6
    assert public["approval_probability"] is None and record.threshold is None
    assert public["non_default_probability"]==pytest.approx(1-expected)
    assert public["xai_report"]["prediction_probability"]=={"default":record.default_probability,"non_default":record.non_default_probability}
    assert public["score_semantics"]=="DEFAULT_PROBABILITY"
    assert record.model_reference.calibration_rows==2000 and record.outcome_definition.horizon_months==12
    assert public["xai_report"]["shap_summary"]["shap_available"] is False
    with SessionLocal() as db:
        assert db.query(LoanDecisionLog).filter_by(application_id=record.application_id).one().raw_response==public
        assert db.get(ReviewCase,record.application_id).current_response==public
        telemetry=db.get(MonitoringObservation,record.decision_id).payload
        assert telemetry["probability"]==expected and telemetry["recommendation"] is True
        assert telemetry["score_semantics"]=="DEFAULT_PROBABILITY"


@pytest.mark.parametrize("delta,decision",[(0,"APPROVED"),(.000001,"REJECTED")])
def test_pd_limit_boundary_is_inclusive_and_never_inverted(pd_app,delta,decision):
    client,tenant,release,bundle,prepare=pd_app
    raw=client.post("/api/v1/evaluate",json=prepare()).json()["decision_record"]
    raw.pop("loan_eligible");raw.pop("non_default_probability")
    raw["default_probability"]=release.pd_threshold+delta;raw["decision"]=decision
    assert parse_record(raw).decision==decision
    wrong={**raw,"decision":"REJECTED" if decision=="APPROVED" else "APPROVED"}
    with pytest.raises(ValidationError):parse_record(wrong)


def test_current_approval_classifier_cannot_be_used_as_pd_release(calibrated_release,monkeypatch):
    root,release,checksum,_,_=calibrated_release
    monkeypatch.setenv("PD_RELEASE_ROOT",str(root))
    with pytest.raises(ValueError,match="Synthetic"):
        read_release(release.release_id,data_mode="LIVE")
    with pytest.raises(ValueError):read_release("../models/loan_approval_model_xgb.joblib",data_mode="SYNTHETIC_DEMO")
    import io,joblib
    from sklearn.linear_model import LogisticRegression
    classifier=io.BytesIO();joblib.dump(LogisticRegression().fit([[0],[1]],[0,1]),classifier)
    with pytest.raises(ValueError):pd_service._bundle(classifier.getvalue())


def test_activation_rejects_synthetic_release_in_live_mode(pd_app,monkeypatch):
    client,tenant,release,bundle,prepare=pd_app
    monkeypatch.setitem(app.state._state,"data_mode","LIVE")
    response=client.post("/api/v1/models/pd/activate",json=command(release_id=release.release_id,expected_generation=1))
    assert response.status_code==409 and "Synthetic" in response.text


def test_changed_release_during_inference_becomes_a_recorded_review(pd_app,monkeypatch):
    client,tenant,release,bundle,prepare=pd_app
    original=workflow.predict_application
    def race(features,serving):
        result=original(features,serving)
        with SessionLocal() as db:
            db.query(PDDeployment).filter_by(tenant_id=tenant).update({"generation":PDDeployment.generation+1});db.commit()
        return result
    monkeypatch.setattr(workflow,"predict_application",race)
    response=client.post("/api/v1/evaluate",json=prepare())
    assert response.status_code==200,response.text
    assert response.json()["decision"]=="REVIEW_REQUIRED" and "PD_DEPLOYMENT_CHANGED" in response.json()["decision_record"]["reason_codes"]
    assert response.json()["default_probability"] is not None


def test_no_active_pd_model_requires_review_without_legacy_fallback(pd_app):
    client,tenant,release,bundle,prepare=pd_app
    with SessionLocal() as db:db.query(PDDeployment).filter_by(tenant_id=tenant).delete();db.commit()
    response=client.post("/api/v1/evaluate",json=prepare())
    assert response.status_code==200 and response.json()["decision"]=="REVIEW_REQUIRED"
    assert "MODEL_DEPLOYMENT_UNAVAILABLE" in response.json()["decision_record"]["reason_codes"]
    assert response.json()["default_probability"] is None and response.json()["approval_probability"] is None


def test_pd_response_rejects_approval_probability_or_forged_pd(pd_app):
    from api.schemas import FinalDecisionResponse
    client,tenant,release,bundle,prepare=pd_app
    public=client.post("/api/v1/evaluate",json=prepare()).json()
    for change in ({"approval_probability":.99},{"default_probability":.99},{"score_semantics":"APPROVAL_PROBABILITY"}):
        with pytest.raises(ValidationError):FinalDecisionResponse.model_validate({**public,**change})


def test_calibrated_release_fails_closed_after_artifact_tampering(pd_app,monkeypatch,tmp_path_factory):
    import shutil
    client,tenant,release,bundle,prepare=pd_app
    source=pd_service.registry_root()/release.release_id
    # Keep the copy below Windows' path limit even inside a sandbox temp root.
    destination=tmp_path_factory.mktemp("tamper")/release.release_id;shutil.copytree(source,destination)
    (destination/"model.joblib").write_bytes(b"not-a-model")
    monkeypatch.setenv("PD_RELEASE_ROOT",str(destination.parent))
    public=client.post("/api/v1/evaluate",json=prepare()).json()
    assert public["decision"]=="REVIEW_REQUIRED" and public["default_probability"] is None


def test_pd_activation_and_metadata_are_tenant_and_role_scoped(pd_app):
    client,tenant,release,bundle,prepare=pd_app
    current=client.get("/api/v1/models/pd").json()["deployments"][0]
    assert current["status"]=="AVAILABLE" and current["pd_threshold"]==release.pd_threshold
    assert current["score_semantics"]=="DEFAULT_PROBABILITY"
    app.dependency_overrides[authenticated_principal]=lambda:Principal("other","other-tenant",("auditor",))
    assert client.get("/api/v1/models/pd").json()=={"deployments":[]}
    response=client.post("/api/v1/models/pd/activate",json=command(release_id=release.release_id,expected_generation=0))
    assert response.status_code==403


def test_activation_generation_change_blocks_human_acceptance(pd_app):
    client,tenant,release,bundle,prepare=pd_app
    public=client.post("/api/v1/evaluate",json=prepare()).json()
    identifier=public["decision_record"]["application_id"]
    def action(name,version):
        return client.post(f"/api/v1/review-cases/{identifier}/actions",json={"request_id":uuid.uuid4().hex,"expected_version":version,
            "action":name,"justification":"Reviewed current calibrated PD release and supporting evidence.","reason_codes":["MODEL_REVIEWED"],"evidence_refs":["fixture:pd-proof"]})
    assert action("CLAIM",1).status_code==200
    with SessionLocal() as db:db.query(PDDeployment).filter_by(tenant_id=tenant).update({"generation":PDDeployment.generation+1});db.commit()
    assert action("ACCEPT",2).status_code==409


def test_failed_final_validation_cannot_be_packaged(calibrated_release,tmp_path):
    import shutil
    from pipeline.release_pd import build_release
    root,release,checksum,data,report=calibrated_release
    source=data.parents[1]/"run";copy_run=tmp_path/"invalid-run";shutil.copytree(source,copy_run)
    failed={**report,"test_policy_meets_point_estimate_constraints":False}
    blob=json.dumps(failed).encode();(copy_run/"final_test_report.json").write_bytes(blob)
    (copy_run/"final_test_report.sha256").write_text(pd_service.sha(blob))
    with pytest.raises(ValueError,match="successful"):
        build_release(copy_run,reviewed_by="test",evidence_ref="fixture",justification="Synthetic failed-validation fixture.",root=tmp_path/"registry")


def test_expired_release_cannot_score(calibrated_release,monkeypatch):
    root,release,checksum,_,_=calibrated_release
    monkeypatch.setenv("PD_RELEASE_ROOT",str(root))
    future=release.valid_until+timedelta(seconds=1)
    class Later(datetime):
        @classmethod
        def now(cls,tz=None):return future if tz else future.replace(tzinfo=None)
    monkeypatch.setattr(pd_service,"datetime",Later)
    with pytest.raises(ValueError,match="valid"):
        read_release(release.release_id,data_mode="SYNTHETIC_DEMO")
