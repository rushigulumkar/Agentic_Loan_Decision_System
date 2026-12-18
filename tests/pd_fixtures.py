"""Explicit mock PD boundary for tests of other independently tested workflow stages."""
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import numpy as np
from serving.contracts import ModelReference,DefaultOutcome
from rules.policy_evidence import EvidenceResult
from tests.policy_fixtures import guidelines


def outcome():
    return DefaultOutcome(column="default_90dpd_12m",dpd_threshold=90,horizon_months=12,
        description="Synthetic fixture: 90+ DPD within 12 calendar months.")


def reference(model_version="sha256:model-test",preprocessing_version="sha256:preprocessor-test",pd_threshold=.2,model_name="fixture-pd"):
    return ModelReference(deployment_id="fixture-pd-deployment",generation=1,release_id="fixture-pd-release",release_sha256="a"*64,
        run_id="fixture-pd-run",product="personal",data_mode="LIVE",model_name=model_name,model_version=model_version,
        preprocessing_version=preprocessing_version,pd_threshold=pd_threshold,outcome_definition=outcome(),calibration_method="sigmoid",
        calibration_rows=100,valid_until=datetime.now(timezone.utc)+timedelta(days=1))


def mock_pd_serving(monkeypatch,workflow,evidence=None,**kwargs):
    from serving import service
    evidence=evidence or EvidenceResult.model_validate(guidelines()["evidence_result"])
    ref=reference(**kwargs)
    model=SimpleNamespace(reference=ref,bundle=SimpleNamespace(feature_specs=[]),prepare=lambda data:np.zeros((1,8)),predict=lambda frame:.1)
    monkeypatch.setattr(workflow,"load_serving_model",lambda *a,**k:model)
    monkeypatch.setattr(service,"load_serving_model",lambda *a,**k:model)
    monkeypatch.setattr(workflow,"validate_pd_policy_from_reference",lambda *a,**k:evidence)
    monkeypatch.setattr(service,"fence_model",lambda *a,**k:None)
    monkeypatch.setattr(service,"guard_response",lambda db,tenant,data,response:response)
    return model


def automatic(data,p=.9):
    """Historical test input p is an approval-label score; emit an explicit modern PD fixture."""
    from agents.decision_engine import DecisionCheck,REQUIRED_CHECKS,finalize_decision,project_record
    from agents.cashflow import Assessment,Stress
    from monitoring.contracts import MonitorAssessment
    evidence=EvidenceResult.model_validate(guidelines()["evidence_result"])
    ref=reference(pd_threshold=.445)
    cash=Assessment(status="PASS",reason_codes=(),reasons=(),consent_id="fixture",consent_version=1,evidence_id="fixture",evidence_sha256="f"*64,
        policy_evidence=evidence,monthly_income_inr=100000,monthly_obligations_inr=0,living_expenses_inr=0,disposable_before_emi_inr=100000,
        stress_tests=tuple(Stress(scenario=s,income_inr=100000,emi_inr=1000,disposable_after_emi_inr=99000,foir_pct=1,passes=True)
            for s in ("BASE","INCOME_SHOCK","RATE_SHOCK","COMBINED")))
    monitoring=MonitorAssessment(status="PASS",score_semantics="DEFAULT_PROBABILITY",deployment_id="fixture",generation=1,
        baseline_id="fixture",baseline_sha256="b"*64,policy_evidence=evidence)
    record=finalize_decision(data["application_id"],[DecisionCheck(name=n,status="PASS",code="PASS",message="Isolated fixture check") for n in REQUIRED_CHECKS],
        default_probability=1-p,pd_threshold=ref.pd_threshold,model_reference=ref,outcome_definition=ref.outcome_definition,
        pd_policy_evidence=evidence,model_name=ref.model_name,model_version=ref.model_version,preprocessing_version=ref.preprocessing_version,
        policy_version="fixture-pd-policy",cashflow_assessment=cash,monitoring_assessment=monitoring)
    return project_record(record)
