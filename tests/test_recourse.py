import copy
import uuid
from datetime import datetime,timezone,timedelta
from unittest.mock import Mock
import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient
from api.app import app
from api.auth import Principal,authenticated_principal
from agents import recourse
from agents.decision_engine import DecisionCheck,REQUIRED_CHECKS,finalize_decision,project_record,normalize_evidence,review_response
from rules.policy_evidence import Snapshot,Binding,EvidenceResult,retrieve,digest
from tests.policy_fixtures import guidelines
from utils.db_utils import SessionLocal
from utils.review_models import ReviewCase,RecourseRun,ReviewEvent


@pytest.fixture
def base():
    return {"application_id":"REC-"+uuid.uuid4().hex,"loan_type":"personal","age_years":35,
        "bureau_score":790,"monthly_income_inr":50000,"requested_amount_inr":300000,
        "existing_monthly_obligations_inr":5000,"tenure_months":12,"interest_rate_annual_pct":12,
        "pep_flag":False,"kfs_provided":True,"ovd_provided":True,"ovd_type":"PAN","kyc_mode":"Offline",
        "gender":"Female","pin_code":110001,"processing_fee_inr":1000,"other_charges_inr":0}


@pytest.fixture
def evidence(monkeypatch):
    policy=recourse.load_policy();limits=policy.products["personal"]
    original=EvidenceResult.model_validate(guidelines()["evidence_result"])
    binding=Binding(binding_id="recourse-fixture",rule="RECOURSE_LIMITS",product="personal",source_type="LENDER_POLICY",
        value_sha256=digest(limits.model_dump(mode="json")),evidence_ids=(original.citations[0].evidence_id,),review_status="APPROVED",
        reviewed_by="fixture-reviewer",reviewed_on=original.context.as_of)
    snapshot=Snapshot(citations=original.citations,bindings=(*original.bindings,binding))
    checksum=digest(snapshot.model_dump(mode="json"))
    def lookup(application,**kwargs):
        result=retrieve(snapshot,checksum,original.context,kwargs.get("rule_values",{}))
        return {"retrieval_status":"complete" if not result.unresolved else "incomplete",
            "feature_guidelines":{"fixture-1":{"summary":"Fixture policy"}},"evidence_result":result.model_dump(mode="json")}
    monkeypatch.setattr(recourse,"retrieve_feature_guidelines",lookup)
    return EvidenceResult.model_validate(lookup({},rule_values={"RECOURSE_LIMITS":limits.model_dump(mode="json")})["evidence_result"]),lookup


@pytest.fixture
def evaluator(evidence):
    ev,_=evidence
    def assess(data):
        aligned,metrics,issues=normalize_evidence(data,["personal"])
        bad=issues or data.get("pep_flag") or metrics.foir_total_obligations_pct>50 or data["bureau_score"]<720
        if bad:
            checks=[DecisionCheck(name="hard_policy",status="FAILED",code="POLICY_REVIEW",message="Fixture policy requires review")]
            record=finalize_decision(data["application_id"],checks,policy_evidence=ev,financial_metrics=metrics)
        else:
            checks=[DecisionCheck(name=name,status="PASS",code="PASS",message="Fixture check") for name in REQUIRED_CHECKS]
            record=finalize_decision(data["application_id"],checks,approval_probability=.9,threshold=.555,
                engine_version="3.0.0",model_name="fixture",model_version="fixture-v1",preprocessing_version="fixture-v1",policy_version="fixture-v1",
                financial_metrics=metrics,policy_evidence=ev)
        return project_record(record)
    return Mock(evaluate_application=Mock(side_effect=assess))


def request(**changes):
    return recourse.RecourseRequest(request_id=uuid.uuid4().hex,expected_version=1,
        minimum_net_disbursement_inr=50000,**changes)


def prior(base):return review_response(base["application_id"],"AFFORDABILITY","Affordability needs review")


def test_verified_amount_and_tenure_options_show_interest_tradeoff(base,evaluator):
    original=copy.deepcopy(base)
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert report["status"]=="VERIFIED_OPTIONS"
    assert report["evaluated"]<=12
    assert any("TENURE" in option["strategy"] and option["interest_change_inr"]>0 for option in report["options"])
    assert any("AMOUNT" in option["strategy"] for option in report["options"])
    for option in report["options"]:
        assert option["verification_response"]["decision"]=="APPROVED"
        assert option["verification_response"]["decision_record"]["purpose"]=="RECOURSE_SCENARIO"
        assert option["cost"]["foir_pct"]<=50
        assert option["cost"]["net_disbursement_inr"]>=50000
        assert option["remaining_conditions"]
        assert set(option["changes"])<={"requested_amount_inr","tenure_months","existing_monthly_obligations_inr"}
    assert base==original
    for call in evaluator.evaluate_application.call_args_list:
        candidate=call.args[0]
        assert candidate["gender"]==base["gender"] and candidate["age_years"]==base["age_years"]
        assert candidate["monthly_income_inr"]==base["monthly_income_inr"]
        assert "proposed_emi_inr" not in candidate


def test_borrower_offer_candidates_use_product_steps_and_fees_before_evaluation(base,evaluator):
    from api.portal import prepare_offer_candidate, quote
    report=recourse.generate_recourse(base,prior(base),request(),evaluator,candidate_preparer=prepare_offer_candidate)
    assert report["options"]
    for option in report["options"]:
        cost=option["cost"]
        priced=quote(cost["principal_inr"],cost["tenure_months"])
        assert cost["assumed_fees_inr"]==priced["processing_fee_inr"]+priced["other_charges_inr"]
    for call in evaluator.evaluate_application.call_args_list:
        candidate=call.args[0]
        priced=quote(candidate["requested_amount_inr"],candidate["tenure_months"])
        assert candidate["processing_fee_inr"]==priced["processing_fee_inr"]


def test_whole_debt_quote_cash_budget_and_closure_conditions(base,evaluator):
    base.update(existing_monthly_obligations_inr=25000,monthly_income_inr=60000)
    quote={"debt_id":"debt-1","settlement_amount_inr":50000,"prepayment_fee_inr":1000,
        "released_monthly_payment_inr":22000,"quoted_on":datetime.now(timezone.utc).date(),
        "evidence_ref":"payoff:1","verified_by_caller":True}
    req=request(available_cash_inr=61000,minimum_cash_reserve_inr=10000,cash_evidence_ref="cash:1",debt_payoffs=[quote])
    report=recourse.generate_recourse(base,prior(base),req,evaluator)
    debt_options=[o for o in report["options"] if o["payoff_debt_ids"]]
    assert debt_options
    for option in debt_options:
        assert option["cost"]["debt_settlement_cash_inr"]==51000
        assert option["cost"]["released_monthly_debt_payment_inr"]==22000
        assert any("closure" in text for text in option["remaining_conditions"])
    req=request(available_cash_inr=100, cash_evidence_ref="cash:1",debt_payoffs=[quote])
    assert all(not o["payoff_debt_ids"] for o in recourse.generate_recourse(base,prior(base),req,evaluator)["options"])


@pytest.mark.parametrize("change",[{"verified_by_caller":False},{"quoted_on":"2000-01-01"},{"quoted_on":"2099-01-01"}])
def test_unverified_or_stale_payoff_quotes_cannot_free_monthly_payment(base,evaluator,change):
    quote={"debt_id":"debt-1","settlement_amount_inr":1000,"released_monthly_payment_inr":4000,
        "quoted_on":datetime.now(timezone.utc).date(),"evidence_ref":"payoff:1","verified_by_caller":True,**change}
    report=recourse.generate_recourse(base,prior(base),request(available_cash_inr=10000,cash_evidence_ref="cash:1",debt_payoffs=[quote]),evaluator)
    assert all(not o["payoff_debt_ids"] for o in report["options"])
    assert report["conditions"]


@pytest.mark.parametrize("change",[{"kfs_provided":False},{"ovd_provided":False},{"monthly_income_inr":None}])
def test_missing_evidence_is_not_fixed_by_recoursing_numbers(base,evaluator,change):
    base.update(change)
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert report["status"]=="EVIDENCE_REQUIRED" and report["options"]==[]
    evaluator.evaluate_application.assert_not_called()


def test_failed_policy_or_low_score_never_produces_an_option(base,evaluator):
    base["pep_flag"]=True
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert not report["options"]
    assert all(t["verification_response"]["decision"]=="REVIEW_REQUIRED" for t in report["trials"])


def test_zero_interest_costs_and_age_at_maturity_cap(base,evaluator):
    base.update(interest_rate_annual_pct=0,age_years=64)
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert report["options"]
    assert all(o["cost"]["estimated_interest_inr"]==0 for o in report["options"])
    assert all(64+o["cost"]["tenure_months"]/12<=65 for o in report["options"])


def test_missing_recourse_binding_and_evaluator_failure_are_not_feasible(base,evaluator,monkeypatch):
    monkeypatch.setattr(recourse,"retrieve_feature_guidelines",lambda *a,**k:{"retrieval_status":"unavailable"})
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert report["status"]=="POLICY_REVIEW_REQUIRED"
    evaluator.evaluate_application.assert_not_called()


def test_snapshot_drift_invalidates_previously_found_options(base,evaluator,evidence):
    ev,_=evidence
    original=evaluator.evaluate_application.side_effect
    count=0
    def drifting(data):
        nonlocal count
        count+=1
        raw=original(data)
        if count>1:raw["decision_record"]["policy_evidence"]["snapshot_sha256"]="f"*64
        return raw
    evaluator.evaluate_application.side_effect=drifting
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert report["status"]=="ASSESSMENT_CHANGED" and not report["options"]


def test_duplicate_debt_and_unpermitted_changes_rejected():
    quote={"debt_id":"same","settlement_amount_inr":1000,"released_monthly_payment_inr":100,
        "quoted_on":"2026-01-01","evidence_ref":"doc"}
    with pytest.raises(ValidationError):request(debt_payoffs=[quote,quote])
    with pytest.raises(ValidationError):request(monthly_income_inr=100000)


def test_real_authoritative_engine_verifies_candidate_policies_and_model(base,evidence,monkeypatch):
    from agents import orchestrator, xai_agent
    ev,lookup=evidence
    from tests.cashflow_fixtures import mock_cashflow
    mock_cashflow(monkeypatch, orchestrator, ev)
    monkeypatch.setattr(orchestrator,"retrieve_feature_guidelines",lookup)
    monkeypatch.setattr(orchestrator,"check_rbi_compliance",lambda *a,**k:{
        "evaluation_status":"complete","is_compliant":True,"compliance_score":1,
        "hard_violations":[],"hard_warnings":[],"soft_violations":[],"explanation":"Fixture soft check",
        "loan_type":"personal","rules_applied":[],"rag_guidelines_used":["fixture-1"]})
    monkeypatch.setattr(xai_agent,"explain_decision",lambda record,*args: __import__('agents.decision_engine',fromlist=['render_explanations']).render_explanations(record))
    report=recourse.generate_recourse(base,prior(base),request(),orchestrator.LoanDecisionOrchestrator())
    assert report["options"]
    assert all(o["verification_response"]["decision_record"]["model_version"].startswith("sha256:") for o in report["options"])


def test_authenticated_recourse_is_persisted_and_does_not_resolve_case(base,evaluator,monkeypatch):
    from api.routes import evaluate as route
    original=prior(base)
    from api.routes.evaluate import _normalize_to_schema
    from api.schemas import FinalDecisionResponse
    public=FinalDecisionResponse(**_normalize_to_schema(original,base["application_id"])).model_dump(mode="json")
    with SessionLocal() as db:
        db.add(ReviewCase(application_id=base["application_id"],tenant_id="test-tenant",status="OPEN",version=1,
            original_response=public,current_response=public,application_data=base));db.commit()
    monkeypatch.setattr(route,"_get_orchestrator",lambda:evaluator)
    client=TestClient(app);req=request().model_dump(mode="json")
    endpoint=f"/api/v1/review-cases/{base['application_id']}/recourse"
    response=client.post(endpoint,json=req)
    assert response.status_code==200,response.text
    report=response.json()
    assert report["options"]
    assert client.post(endpoint,json=req).json()==report
    assert client.post(endpoint,json={**req,"minimum_net_disbursement_inr":100000}).status_code==409
    with SessionLocal() as db:
        case=db.query(ReviewCase).filter_by(application_id=base["application_id"]).one()
        assert case.version==1 and case.current_response==public
        assert db.query(ReviewEvent).filter_by(application_id=base["application_id"]).count()==0
        assert db.query(RecourseRun).filter_by(application_id=base["application_id"]).one().report==report
    app.dependency_overrides[authenticated_principal]=lambda:Principal("other","other-tenant",("reviewer",))
    assert client.get(endpoint+"/"+report["run_id"]).status_code==404


def test_unknown_fees_and_verification_errors_never_make_feasible_options(base,evaluator):
    base.pop("other_charges_inr")
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert report["status"]=="PRICING_EVIDENCE_REQUIRED"
    evaluator.evaluate_application.assert_not_called()
    base["other_charges_inr"]=0
    evaluator.evaluate_application.side_effect=RuntimeError("offline")
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert not report["options"] and report["evaluated"]<=12
    assert all("verification_error" in trial for trial in report["trials"])


def test_cash_release_cannot_exceed_existing_obligations(base,evaluator):
    quote={"debt_id":"too-large","settlement_amount_inr":1000,"released_monthly_payment_inr":99999,
        "quoted_on":datetime.now(timezone.utc).date(),"evidence_ref":"payoff:1","verified_by_caller":True}
    report=recourse.generate_recourse(base,prior(base),request(available_cash_inr=10000,cash_evidence_ref="cash:1",debt_payoffs=[quote]),evaluator)
    assert all(not option["payoff_debt_ids"] for option in report["options"])
    assert all(call.args[0]["existing_monthly_obligations_inr"]==5000 for call in evaluator.evaluate_application.call_args_list)


def test_review_record_cannot_be_presented_as_verified_even_with_low_emi(base,evaluator):
    evaluator.evaluate_application.side_effect=lambda data:review_response(data["application_id"],"POLICY_UNAVAILABLE","Policy unavailable")
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert not report["options"]
    assert "POLICY_UNAVAILABLE" in report["unresolved_reason_codes"]


def test_model_drift_on_rejected_candidate_also_invalidates_options(base,evaluator):
    original=evaluator.evaluate_application.side_effect
    count=0
    def changed(data):
        nonlocal count
        count+=1
        raw=original(data)
        if count>1:
            record=raw["decision_record"]
            record.update(model_version="fixture-v2",approval_probability=.1,decision="REJECTED",loan_eligible=False)
        return raw
    evaluator.evaluate_application.side_effect=changed
    report=recourse.generate_recourse(base,prior(base),request(),evaluator)
    assert report["status"]=="ASSESSMENT_CHANGED" and not report["options"]
