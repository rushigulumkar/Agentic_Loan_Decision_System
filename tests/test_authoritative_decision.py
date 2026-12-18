"""Decision consistency, evidence gates, dependency failures and committed audit tests."""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agents import orchestrator as workflow
from tests.policy_fixtures import guidelines as fixture_guidelines
from agents.xai_agent import explain_decision as explain_record_with_attribution
from agents.decision_engine import (
    DecisionCheck, REQUIRED_CHECKS, finalize_decision, normalize_evidence,
    parse_record, project_record, render_explanations,
)
from api.app import app
from api.routes import evaluate as route
from api.schemas import FinalDecisionResponse
from utils.db_utils import LoanDecisionLog, SessionLocal

_preprocess_local_artifact = workflow.preprocess_application
_predict_local_artifact = workflow.predict_application


@pytest.fixture
def application():
    return {"application_id": "TEST-AUTHORITATIVE", "loan_type": "personal",
            "age_years": 35, "bureau_score": 780, "monthly_income_inr": 100000,
            "requested_amount_inr": 300000, "tenure_months": 36,
            "interest_rate_annual_pct": 12, "existing_monthly_obligations_inr": 10000,
            "pep_flag": False, "kfs_provided": True, "ovd_provided": True,
            "ovd_type": "PAN", "kyc_mode": "Offline"}


@pytest.fixture
def dependencies(monkeypatch):
    from tests.cashflow_fixtures import mock_cashflow
    mock_cashflow(monkeypatch, workflow)
    retrieval = Mock(return_value=fixture_guidelines())
    compliance = Mock(return_value={
        "evaluation_status": "complete", "is_compliant": True, "compliance_score": 1.0,
        "hard_violations": [], "hard_warnings": [], "soft_violations": [],
        "explanation": "Required checks completed.", "loan_type": "personal",
        "rules_applied": ["BUREAU_MIN", "FOIR_MAX"], "rag_guidelines_used": ["loan_type"],
    })
    preprocessing = Mock(return_value=(np.zeros((1, 25)), "sha256:preprocessor-test"))
    prediction = Mock(return_value=(0.1, Mock(), "sha256:model-test"))
    monkeypatch.setattr(workflow, "retrieve_feature_guidelines", retrieval)
    monkeypatch.setattr(workflow, "check_rbi_compliance", compliance)
    monkeypatch.setattr(workflow, "preprocess_application", preprocessing)
    monkeypatch.setattr(workflow, "predict_application", prediction)
    from agents import xai_agent
    monkeypatch.setattr(xai_agent, "explain_decision", lambda record, *args: render_explanations(record))
    return {"retrieval": retrieval, "compliance": compliance, "preprocessing": preprocessing, "prediction": prediction}


@pytest.mark.parametrize("probability,status", [(0.1, "APPROVED"), (0.8, "REJECTED"), (0.2, "APPROVED"), (0.200001, "REJECTED")])
def test_threshold_is_the_only_eligibility_decision(application, dependencies, probability, status):
    dependencies["prediction"].return_value = (probability, Mock(), "sha256:model-test")
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    public = FinalDecisionResponse(**route._normalize_to_schema(raw, application["application_id"]))
    assert public.decision.value == status == public.decision_record.decision
    assert public.loan_eligible is (status == "APPROVED")
    assert public.default_probability == probability
    assert public.approval_probability is None
    assert public.xai_report.shap_summary["decision"] == status
    assert f"APPLICATION STATUS: {status}" in public.xai_report.customer_summary
    dependencies["prediction"].assert_called_once()


@pytest.mark.parametrize("field", ["bureau_score", "monthly_income_inr", "existing_monthly_obligations_inr", "pep_flag", "kfs_provided", "ovd_provided", "ovd_type", "kyc_mode"])
def test_missing_evidence_requires_review_without_inference(application, dependencies, field):
    application.pop(field)
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    assert raw["decision"] == "REVIEW_REQUIRED"
    assert raw["approval_probability"] is None
    assert raw["loan_eligible"] is False
    dependencies["prediction"].assert_not_called()
    dependencies["retrieval"].assert_not_called()


@pytest.mark.parametrize("change", [
    {"loan_type": "business"}, {"loan_type": "msme"}, {"pep_flag": True},
    {"kfs_provided": False}, {"ovd_provided": False}, {"bureau_score": 600},
    {"foir_total_obligations_pct": 1}, {"proposed_emi_inr": 1},
    {"loan_type": "housing", "property_value_inr": None},
    {"loan_type": "housing", "property_value_inr": 1000000, "ltv_ratio": 0.1},
])
def test_failed_checks_require_review(application, dependencies, change):
    application.update(change)
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    assert raw["decision"] == "REVIEW_REQUIRED"
    assert any(c["status"] != "PASS" for c in raw["decision_record"]["checks"])
    dependencies["prediction"].assert_not_called()


@pytest.mark.parametrize("dependency,code", [("retrieval", "POLICY_RETRIEVAL_UNAVAILABLE"),
    ("compliance", "SOFT_COMPLIANCE_UNAVAILABLE"), ("preprocessing", "PREPROCESSING_UNAVAILABLE"),
    ("prediction", "MODEL_PREDICTION_UNAVAILABLE")])
def test_dependency_errors_do_not_become_approval_or_rejection(application, dependencies, dependency, code):
    dependencies[dependency].side_effect = RuntimeError("service down")
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    assert raw["decision"] == "REVIEW_REQUIRED"
    assert code in raw["decision_record"]["reason_codes"]


@pytest.mark.parametrize("result", [{}, {"retrieval_status": "unavailable"}, {"retrieval_status": "incomplete"}])
def test_incomplete_retrieval_is_not_a_pass(application, dependencies, result):
    dependencies["retrieval"].return_value = result
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    assert raw["decision"] == "REVIEW_REQUIRED"
    dependencies["compliance"].assert_not_called()


@pytest.mark.parametrize("probability", [float("nan"), float("inf"), -0.1, 1.1])
def test_invalid_model_probability_requires_review(application, dependencies, probability):
    dependencies["prediction"].return_value = (probability, Mock(), "sha256:model-test")
    assert workflow.LoanDecisionOrchestrator().evaluate_application(application)["decision"] == "REVIEW_REQUIRED"


def test_recalculates_zero_interest_emi_foir_and_ltv(application):
    application.update(loan_type="housing", interest_rate_annual_pct=0, requested_amount_inr=360000,
                       property_value_inr=600000, existing_monthly_obligations_inr=5000)
    normalized, metrics, issues = normalize_evidence(application, ["housing"])
    assert issues == []
    assert normalized["proposed_emi_inr"] == metrics.proposed_emi_inr == 10000
    assert normalized["foir_total_obligations_pct"] == 15
    assert normalized["ltv_ratio"] == 0.6


def test_conflicting_legacy_fields_and_generated_text_cannot_override_record(application, dependencies):
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    raw.update(decision="REJECTED", loan_eligible=False, selected_model="other", approval_probability=0.01)
    raw["explanations"]["customer_explanation"] = "LOAN REJECTED"
    public = FinalDecisionResponse(**route._normalize_to_schema(raw, application["application_id"]))
    assert public.decision.value == "APPROVED"
    assert public.default_probability == 0.1
    assert "REJECTED" not in public.xai_report.customer_summary


def test_invalid_record_and_wrong_application_require_review(application, dependencies):
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    for corrupted in ({}, {**raw, "decision_record": {**raw["decision_record"], "decision": "REJECTED"}}, raw):
        public = FinalDecisionResponse(**route._normalize_to_schema(corrupted, "ANOTHER-APPLICATION"))
        assert public.decision.value == "REVIEW_REQUIRED"


def test_response_schema_rejects_contradictions(application, dependencies):
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    public = route._normalize_to_schema(raw, application["application_id"])
    for field, value in (("decision", "REJECTED"), ("loan_eligible", False), ("approval_probability", 0.1)):
        with pytest.raises(ValidationError):
            FinalDecisionResponse(**{**public, field: value})
    public["xai_report"]["customer_summary"] = "Rejected"
    with pytest.raises(ValidationError):
        FinalDecisionResponse(**public)


@pytest.mark.parametrize("status", ["APPROVED", "REJECTED", "REVIEW_REQUIRED"])
def test_api_response_exactly_matches_committed_audit(application, dependencies, monkeypatch, status):
    dependencies["prediction"].return_value = (0.1 if status == "APPROVED" else 0.8, Mock(), "sha256:model-test")
    if status == "REVIEW_REQUIRED":
        application.pop("ovd_provided")
    monkeypatch.setattr(route, "_get_orchestrator", workflow.LoanDecisionOrchestrator)
    response = TestClient(app).post("/api/v1/evaluate", json=application)
    assert response.status_code == 200, response.text
    public = response.json()
    assert public["decision"] == status
    with SessionLocal() as db:
        entry = db.query(LoanDecisionLog).filter_by(application_id=public["decision_record"]["application_id"]).one()
        assert entry.raw_response == public
        assert entry.decision == public["decision"]
        assert entry.model_used == public["selected_model"]
        assert entry.compliance_status == public["compliance_result"]["evaluation_status"]
        metrics = public["decision_record"]["financial_metrics"]
        assert entry.foir_pct == (metrics["foir_total_obligations_pct"] if metrics else None)
        assert entry.risk_grade == public["risk_assessment"]["grade"]


def test_api_does_not_deliver_a_decision_when_audit_commit_fails(application, dependencies, monkeypatch):
    monkeypatch.setattr(route, "_get_orchestrator", workflow.LoanDecisionOrchestrator)
    monkeypatch.setattr(route, "log_decision", Mock(side_effect=RuntimeError("audit unavailable")))
    response = TestClient(app).post("/api/v1/evaluate", json=application)
    assert response.status_code == 503
    assert "decision" not in response.json()


def test_manual_review_has_no_fabricated_probability_or_risk(application):
    raw = workflow.LoanDecisionOrchestrator().evaluate_application({"application_id": "EMPTY"})
    public = FinalDecisionResponse(**route._normalize_to_schema(raw, "EMPTY"))
    assert public.approval_probability is None
    assert public.xai_report.prediction_probability == {}
    assert public.risk_assessment.risk_score_10 is None
    assert public.risk_assessment.grade is None


def test_automatic_record_requires_completed_checks_and_matching_score():
    checks = [DecisionCheck(name=name, status="PASS", code="PASS", message="Checked") for name in REQUIRED_CHECKS]
    record = finalize_decision("APP", checks, approval_probability=0.9, threshold=0.555,
                               engine_version="3.0.0", model_name="xgb", model_version="v1", preprocessing_version="v1", policy_version="v1")
    assert parse_record(record.model_dump(mode="json")) == record
    with pytest.raises(ValidationError):
        record.decision = "REJECTED"
    with pytest.raises(ValidationError):
        parse_record({**record.model_dump(mode="json"), "checks": []})


@pytest.mark.parametrize("llm_output", ["not json", "{}", '{"soft_violations": null}',
    '{"soft_violations": {}}', '{"soft_violations": [{"severity": "unknown"}]}'])
def test_malformed_soft_compliance_cannot_silently_pass(application, monkeypatch, llm_output):
    from agents import compliance_agent
    from rules.rule_engine import evaluate_hard_constraints
    llm = Mock()
    llm.invoke.return_value = llm_output
    monkeypatch.setattr(compliance_agent, "get_llm", lambda: llm)
    with pytest.raises(compliance_agent.ComplianceCheckUnavailable):
        compliance_agent.evaluate_soft_compliance(application, fixture_guidelines(),
            evaluate_hard_constraints(application, "personal"))


def test_mock_provider_is_not_compliance_evidence(application, monkeypatch):
    from agents import compliance_agent
    from utils.llm_utility import MockLLM
    from rules.rule_engine import evaluate_hard_constraints
    monkeypatch.setattr(compliance_agent, "get_llm", MockLLM)
    with pytest.raises(compliance_agent.ComplianceCheckUnavailable):
        compliance_agent.evaluate_soft_compliance(application, fixture_guidelines(),
            evaluate_hard_constraints(application, "personal"))


def test_explicit_empty_soft_violations_is_a_completed_check(application, monkeypatch):
    from agents import compliance_agent
    from rules.rule_engine import evaluate_hard_constraints
    llm = Mock()
    llm.invoke.return_value = '{"soft_violations": []}'
    monkeypatch.setattr(compliance_agent, "get_llm", lambda: llm)
    assert compliance_agent.evaluate_soft_compliance(application, fixture_guidelines(),
        evaluate_hard_constraints(application, "personal")) == []


@pytest.mark.parametrize("failure", [False, True])
def test_optional_attribution_never_rescores_or_changes_decision(application, dependencies, monkeypatch, failure):
    # Fake SHAP avoids platform DLL dependencies; use the unpatched function directly.
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    record = parse_record(raw["decision_record"])
    values = np.zeros((1, 25))
    values[0, 0] = np.log(9)
    explainer = SimpleNamespace(expected_value=0, shap_values=Mock(return_value=values))
    if failure:
        explainer.shap_values.side_effect = RuntimeError("SHAP unavailable")
    monkeypatch.setitem(sys.modules, "shap", SimpleNamespace(TreeExplainer=lambda model: explainer))
    model = Mock()
    model.predict_proba.side_effect = AssertionError("Explanations must not score again")
    result = explain_record_with_attribution(record, np.zeros((1, 25)), model)
    assert result["raw_data"]["decision"] == record.decision
    assert result["raw_data"]["p_approve"] == record.approval_probability
    assert result["raw_data"]["shap_available"] is False  # raw TreeSHAP is not calibrated-pipeline attribution
    model.predict_proba.assert_not_called()


def test_risk_assessment_failure_requires_review(application, dependencies, monkeypatch):
    monkeypatch.setattr(workflow, "compute_risk_score", Mock(side_effect=RuntimeError("risk failed")))
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    assert raw["decision"] == "REVIEW_REQUIRED"
    assert "RISK_ASSESSMENT_UNAVAILABLE" in raw["decision_record"]["reason_codes"]
    dependencies["prediction"].assert_not_called()


def test_api_missing_flags_are_not_filled_in_as_verified(application, dependencies, monkeypatch):
    application.pop("kfs_provided")
    application.pop("pep_flag")
    monkeypatch.setattr(route, "_get_orchestrator", workflow.LoanDecisionOrchestrator)
    result = TestClient(app).post("/api/v1/evaluate", json=application).json()
    assert result["decision"] == "REVIEW_REQUIRED"
    assert "MISSING_KFS_PROVIDED" in result["decision_record"]["reason_codes"]
    assert "MISSING_PEP_FLAG" in result["decision_record"]["reason_codes"]
    dependencies["prediction"].assert_not_called()


@pytest.mark.parametrize("field", ["age_years", "monthly_income_inr", "bureau_score", "interest_rate_annual_pct", "existing_monthly_obligations_inr"])
def test_api_missing_business_evidence_routes_to_review(application, dependencies, monkeypatch, field):
    application.pop(field)
    monkeypatch.setattr(route, "_get_orchestrator", workflow.LoanDecisionOrchestrator)
    response = TestClient(app).post("/api/v1/evaluate", json=application)
    assert response.status_code == 200
    assert response.json()["decision"] == "REVIEW_REQUIRED"
    dependencies["prediction"].assert_not_called()


@pytest.mark.parametrize("result", [{}, {"evaluation_status": "incomplete"}, {"evaluation_status": "complete"}])
def test_malformed_compliance_result_still_produces_valid_review_response(application, dependencies, result):
    dependencies["compliance"].return_value = result
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    public = FinalDecisionResponse(**route._normalize_to_schema(raw, application["application_id"]))
    assert public.decision.value == "REVIEW_REQUIRED"
    assert "SOFT_COMPLIANCE_UNAVAILABLE" in public.decision_record.reason_codes


def test_invalid_component_output_is_reviewed_and_audited(application, dependencies, monkeypatch):
    orchestrator = workflow.LoanDecisionOrchestrator()
    def malformed_output(data):
        raw = orchestrator.evaluate_application(data)
        raw["risk_assessment"]["risk_score_10"] = "invalid"
        return raw
    monkeypatch.setattr(route, "_get_orchestrator", lambda: SimpleNamespace(evaluate_application=malformed_output))
    response = TestClient(app).post("/api/v1/evaluate", json=application)
    assert response.status_code == 200
    assert response.json()["decision"] == "REVIEW_REQUIRED"
    assert "RESPONSE_VALIDATION_UNAVAILABLE" in response.json()["decision_record"]["reason_codes"]


def test_pd_serving_boundary_creates_a_versioned_record(application, dependencies, monkeypatch):
    monkeypatch.setattr(workflow, "preprocess_application", _preprocess_local_artifact)
    monkeypatch.setattr(workflow, "predict_application", _predict_local_artifact)
    raw = workflow.LoanDecisionOrchestrator().evaluate_application(application)
    public = FinalDecisionResponse(**route._normalize_to_schema(raw, application["application_id"]))
    assert public.decision.value in {"APPROVED", "REJECTED"}
    assert public.decision_record.model_version.startswith("sha256:")
    assert public.decision_record.preprocessing_version.startswith("sha256:")
    assert public.loan_eligible is (public.default_probability <= public.decision_record.pd_threshold)
