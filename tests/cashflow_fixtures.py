"""Isolate pre-existing model/API tests from the new bank-evidence boundary."""
from agents.cashflow import Assessment,Stress
from rules.policy_evidence import EvidenceResult
from tests.policy_fixtures import guidelines


def mock_cashflow(monkeypatch,workflow,evidence=None):
    evidence=evidence or EvidenceResult.model_validate(guidelines()["evidence_result"])
    from tests.monitoring_fixtures import mock_monitoring
    mock_monitoring(monkeypatch,workflow,evidence)
    from tests.pd_fixtures import mock_pd_serving
    mock_pd_serving(monkeypatch,workflow,evidence)
    def assess(data):
        return Assessment(status="PASS",reason_codes=(),reasons=(),consent_id="fixture-consent",consent_version=1,
            evidence_id="fixture-cashflow",evidence_sha256="f"*64,policy_evidence=evidence,
            monthly_income_inr=data["monthly_income_inr"],monthly_obligations_inr=data["existing_monthly_obligations_inr"],
            living_expenses_inr=0,disposable_before_emi_inr=data["monthly_income_inr"]-data["existing_monthly_obligations_inr"]),None
    def stress(cash,data,limits):
        return cash.model_copy(update={"stress_tests":tuple(Stress(scenario=name,income_inr=cash.monthly_income_inr,
            emi_inr=data["proposed_emi_inr"],disposable_after_emi_inr=1,foir_pct=data["foir_total_obligations_pct"],passes=True)
            for name in ("BASE","INCOME_SHOCK","RATE_SHOCK","COMBINED"))})
    monkeypatch.setattr(workflow,"assess_cashflow",assess)
    monkeypatch.setattr(workflow,"stress_test",stress)
    from utils import cashflow_store
    monkeypatch.setattr(cashflow_store,"fence_assessment",lambda *args:None)
