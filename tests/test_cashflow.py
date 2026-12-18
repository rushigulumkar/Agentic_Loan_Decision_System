"""Offline bank-provider boundary, affordability, decision and review integration tests."""
import copy
import json
import uuid
from datetime import datetime,date,timedelta,timezone
from unittest.mock import Mock
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from agents.cashflow import Statement,Limits,analyze,stress_test,month_start_shift,provider_signature,assess_cashflow
from agents import orchestrator as workflow,rag_agent
from agents.decision_engine import ROOT,parse_record,render_explanations
from api.app import app
from api.auth import authenticated_principal,Principal
from api.routes import evaluate as route
from api.routes.cashflow import Grant
from rules.policy_evidence import Binding,EvidenceResult,Snapshot,retrieve,digest
from tests.policy_fixtures import guidelines
from utils.db_utils import SessionLocal,LoanDecisionLog
from utils.review_models import ReviewCase,CashflowConsent,CashflowEvidence
from utils.cashflow_store import load_evidence,verify_current_cashflow

SECRET="synthetic-provider-secret-never-use-in-production-123"
FIXED=datetime(2026,12,16,12,tzinfo=timezone.utc)


def limits():return Limits.model_validate_json((ROOT/"rules/cashflow_policy.json").read_text())


def application():
    return {"application_id":"CF-"+uuid.uuid4().hex,"loan_type":"personal","age_years":35,"bureau_score":780,
        "monthly_income_inr":100000,"existing_monthly_obligations_inr":10000,"essential_monthly_expenses_inr":30000,
        "requested_amount_inr":300000,"tenure_months":36,"interest_rate_annual_pct":12,
        "pep_flag":False,"kfs_provided":True,"ovd_provided":True,"ovd_type":"PAN","kyc_mode":"Offline"}


def statement(now=FIXED,**changes):
    start=month_start_shift(now.date(),-3);end=now.date()
    transactions=[]
    for i in range(3):
        day=month_start_shift(start,i)+timedelta(days=3)
        for category,direction,amount,party in (("SALARY","CREDIT",100000,"employer"),
            ("DEBT_PAYMENT","DEBIT",10000,"creditor"),("ESSENTIAL","DEBIT",20000,"expenses")):
            transactions.append({"transaction_id":f"{i}-{category}","account_ref":"account-opaque",
                "posted_on":day.isoformat(),"category":category,"direction":direction,"amount_inr":amount,"counterparty_ref":party})
    payload={"provider_id":"fixture-bank","provider_statement_id":uuid.uuid4().hex,"tenant_id":"test-tenant",
        "subject_id":"borrower-opaque","consent_id":"test-consent","account_refs":["account-opaque"],
        "coverage_start":start.isoformat(),"coverage_end":end.isoformat(),"fetched_at":now.isoformat(),
        "currency":"INR","coverage_complete":True,"transactions":transactions}
    payload.update(changes)
    return Statement.model_validate(payload)


def test_conservative_income_obligations_expenses_and_four_stresses():
    cash=analyze(statement(),application(),limits(),now=FIXED)
    assert cash.status=="PASS"
    assert cash.observed_income_floor_inr==cash.monthly_income_inr==100000
    assert cash.monthly_obligations_inr==10000 and cash.living_expenses_inr==30000
    assert cash.disposable_before_emi_inr==60000
    cash=stress_test(cash,application(),limits())
    assert [s.scenario for s in cash.stress_tests]==["BASE","INCOME_SHOCK","RATE_SHOCK","COMBINED"]
    assert cash.status=="PASS" and all(s.passes for s in cash.stress_tests)
    assert cash.stress_tests[-1].income_inr==80000
    assert cash.stress_tests[-1].emi_inr>cash.stress_tests[0].emi_inr


@pytest.mark.parametrize("category",["TRANSFER","REFUND","LOAN_PROCEEDS","OTHER_CREDIT"])
def test_nonincome_credits_cannot_verify_income(category):
    payload=statement().model_dump(mode="json")
    for t in payload["transactions"]:
        if t["direction"]=="CREDIT":t["category"]=category
    cash=analyze(Statement.model_validate(payload),application(),limits(),now=FIXED)
    assert cash.status=="REVIEW_REQUIRED" and "INCOME_NOT_VERIFIED" in cash.reason_codes


@pytest.mark.parametrize("change,code",[
    ({"monthly_income_inr":110000},"INCOME_MISMATCH"),
    ({"existing_monthly_obligations_inr":0},"OBLIGATION_MISMATCH"),
    ({"essential_monthly_expenses_inr":None},"EXPENSE_DECLARATION_REQUIRED"),
    ({"existing_monthly_obligations_inr":None},"OBLIGATION_DECLARATION_REQUIRED")])
def test_financial_declaration_discrepancies_require_review(change,code):
    data={**application(),**change}
    assert code in analyze(statement(),data,limits(),now=FIXED).reason_codes


def test_income_floor_does_not_increase_declarations_and_expense_obligation_floors_cannot_be_lowered():
    data=application();data.update(monthly_income_inr=90000,essential_monthly_expenses_inr=1,
        existing_monthly_obligations_inr=9950)
    cash=analyze(statement(),data,limits(),now=FIXED)
    assert cash.status=="PASS" and cash.monthly_income_inr==90000
    assert cash.monthly_obligations_inr==10000 and cash.living_expenses_inr==20000


def test_new_current_month_debt_is_retained():
    payload=statement(coverage_end=FIXED.date().isoformat()).model_dump(mode="json")
    payload["transactions"].append({**payload["transactions"][1],"transaction_id":"new-debt",
        "posted_on":"2026-12-10","counterparty_ref":"new-creditor","amount_inr":5000})
    cash=analyze(Statement.model_validate(payload),application(),limits(),now=FIXED)
    assert cash.observed_obligations_inr==15000 and "OBLIGATION_MISMATCH" in cash.reason_codes


def test_cash_withdrawals_and_other_expenses_count_in_surplus():
    payload=statement().model_dump(mode="json")
    for t in payload["transactions"]:
        if t["category"]=="ESSENTIAL":t.update(category="CASH_WITHDRAWAL",amount_inr=40000)
    cash=analyze(Statement.model_validate(payload),application(),limits(),now=FIXED)
    assert cash.living_expenses_inr==40000 and cash.disposable_before_emi_inr==50000


def test_stress_failures_require_review_even_when_base_affordability_passes():
    data={**application(),"requested_amount_inr":1000000}
    cash=stress_test(analyze(statement(),data,limits(),now=FIXED),data,limits())
    assert cash.stress_tests[0].passes and cash.status=="REVIEW_REQUIRED"
    assert "CASHFLOW_COMBINED_FAILED" in cash.reason_codes


def test_zero_interest_uses_principal_divided_by_months():
    data={**application(),"interest_rate_annual_pct":0}
    cash=stress_test(analyze(statement(),data,limits(),now=FIXED),data,limits())
    assert cash.stress_tests[0].emi_inr==pytest.approx(300000/36)


def test_missing_month_income_and_income_volatility_require_review():
    payload=statement().model_dump(mode="json")
    payload["transactions"][0]["category"]="LOAN_PROCEEDS"
    assert "INCOME_NOT_VERIFIED" in analyze(Statement.model_validate(payload),application(),limits(),now=FIXED).reason_codes
    payload=statement().model_dump(mode="json");payload["transactions"][0]["amount_inr"]=1000000
    assert "VOLATILE_INCOME" in analyze(Statement.model_validate(payload),application(),limits(),now=FIXED).reason_codes


@pytest.mark.parametrize("change,code",[
    ({"coverage_complete":False},"INSUFFICIENT_CASHFLOW_COVERAGE"),
    ({"fetched_at":(FIXED-timedelta(days=8)).isoformat(),"coverage_end":"2026-12-08"},"STALE_OR_FUTURE_STATEMENT"),
    ({"fetched_at":(FIXED+timedelta(seconds=1)).isoformat()},"STALE_OR_FUTURE_STATEMENT")])
def test_incomplete_stale_or_future_statements_require_review(change,code):
    assert code in analyze(statement(**change),application(),limits(),now=FIXED).reason_codes


def test_statement_rejects_duplicate_transactions_out_of_scope_accounts_and_categories():
    raw=statement().model_dump(mode="json")
    duplicate=copy.deepcopy(raw);duplicate["transactions"].append(duplicate["transactions"][0])
    with pytest.raises(ValidationError):Statement.model_validate(duplicate)
    for field,value in (("account_ref","unknown"),("direction","DEBIT"),("posted_on","2027-01-01")):
        broken=copy.deepcopy(raw);broken["transactions"][0][field]=value
        with pytest.raises(ValidationError):Statement.model_validate(broken)
    with pytest.raises(ValidationError):statement(fetched_at="2026-12-10T00:00:00Z")


@pytest.fixture
def imported(monkeypatch):
    monkeypatch.setenv("CASHFLOW_PROVIDER_KEYS",json.dumps({"fixture-bank":SECRET}))
    client=TestClient(app);now=datetime.now(timezone.utc)
    doc=statement(now)
    receipt=Grant(request_id=uuid.uuid4().hex,tenant_id="test-tenant",subject_id=doc.subject_id,provider_id=doc.provider_id,
        purpose="CREDIT_UNDERWRITING",consent_evidence_ref="provider:borrower-authorization-receipt",
        account_refs=list(doc.account_refs),data_start=datetime.combine(doc.coverage_start,datetime.min.time(),timezone.utc),
        data_end=datetime.combine(doc.coverage_end,datetime.min.time(),timezone.utc),expires_at=now+timedelta(days=1))
    body=receipt.model_dump(mode="json");headers={"X-Consent-Signature":provider_signature(receipt,SECRET)}
    response=client.post("/api/v1/cashflow/consents",json=body,headers=headers)
    assert response.status_code==200,response.text
    consent=response.json()
    assert client.post("/api/v1/cashflow/consents",json=body,headers=headers).json()==consent
    doc=doc.model_copy(update={"consent_id":consent["consent_id"],"fetched_at":datetime.now(timezone.utc)})
    header={"X-Provider-Signature":provider_signature(doc,SECRET)}
    response=client.post("/api/v1/cashflow/statements",json=doc.model_dump(mode="json"),headers=header)
    assert response.status_code==200,response.text
    imported=response.json()
    assert client.post("/api/v1/cashflow/statements",json=doc.model_dump(mode="json"),headers=header).json()==imported
    data={**application(),"_tenant_id":"test-tenant","borrower_subject_id":doc.subject_id,"cashflow_evidence_id":imported["evidence_id"]}
    return client,data,doc,consent,receipt


@pytest.fixture
def pipeline(monkeypatch,tmp_path):
    core=EvidenceResult.model_validate(guidelines()["evidence_result"])
    cf=Binding(binding_id="cashflow-fixture",rule="CASHFLOW_LIMITS",product="personal",source_type="LENDER_POLICY",
        value_sha256=digest(limits().model_dump(mode="json")),evidence_ids=(core.citations[0].evidence_id,),
        review_status="APPROVED",reviewed_by="fixture-reviewer",reviewed_on=core.context.as_of)
    snap=Snapshot(citations=core.citations,bindings=(*core.bindings,cf))
    checksum=digest(snap.model_dump(mode="json"))
    from tests.monitoring_fixtures import mock_monitoring
    mock_monitoring(monkeypatch,workflow,core)
    from tests.pd_fixtures import mock_pd_serving
    mock_pd_serving(monkeypatch,workflow,core,model_version="sha256:fixture-model",preprocessing_version="sha256:fixture-prep")
    path=tmp_path/"synthetic-cashflow-policy.json"
    path.write_text(json.dumps({"snapshot":snap.model_dump(mode="json"),"snapshot_sha256":checksum}),encoding="utf-8")
    monkeypatch.setenv("POLICY_SNAPSHOT_PATH",str(path))
    def lookup(data,**kwargs):
        ev=retrieve(snap,checksum,core.context,kwargs["rule_values"])
        return {"retrieval_status":"incomplete" if ev.unresolved else "complete","evidence_result":ev.model_dump(mode="json"),"feature_guidelines":{}}
    monkeypatch.setattr(workflow,"retrieve_feature_guidelines",lookup)
    monkeypatch.setattr(rag_agent,"retrieve_feature_guidelines",lookup)
    monkeypatch.setattr(workflow,"check_rbi_compliance",lambda *a,**k:{"evaluation_status":"complete","is_compliant":True,
        "compliance_score":1,"hard_violations":[],"hard_warnings":[],"soft_violations":[],"explanation":"Offline fixture",
        "loan_type":"personal","rules_applied":[],"rag_guidelines_used":[]})
    prep=Mock(return_value=(np.zeros((1,25)),"sha256:fixture-prep"))
    pred=Mock(return_value=(.1,Mock(),"sha256:fixture-model"))
    monkeypatch.setattr(workflow,"preprocess_application",prep);monkeypatch.setattr(workflow,"predict_application",pred)
    from agents import xai_agent
    monkeypatch.setattr(xai_agent,"explain_decision",lambda record,*args:render_explanations(record))
    monkeypatch.setattr(route,"_get_orchestrator",workflow.LoanDecisionOrchestrator)
    return prep,pred,snap


def test_signed_import_runs_full_pipeline_and_persists_identical_aggregate_evidence(imported,pipeline):
    client,data,doc,consent,_=imported
    response=client.post("/api/v1/evaluate",json=data)
    assert response.status_code==200,response.text
    public=response.json();record=public["decision_record"];cash=record["cashflow_assessment"]
    assert public["decision"]=="APPROVED",record
    assert cash["consent_id"]==consent["consent_id"] and cash["evidence_id"]==data["cashflow_evidence_id"]
    assert len(cash["stress_tests"])==4 and cash["policy_evidence"]["snapshot_sha256"]==record["policy_evidence"]["snapshot_sha256"]
    assert "Verified monthly income: INR 100000.00" in public["xai_report"]["customer_summary"]
    assert "COMBINED" in public["xai_report"]["customer_summary"]
    assert "transactions" not in json.dumps(public) and "transaction_id" not in json.dumps(public)
    with SessionLocal() as db:
        case=db.query(ReviewCase).filter_by(application_id=record["application_id"]).one()
        audit=db.query(LoanDecisionLog).filter_by(application_id=case.application_id).one()
        assert case.current_response==audit.raw_response==public
        assert case.application_data["cashflow_evidence_id"]==cash["evidence_id"]
        assert db.query(CashflowEvidence).filter_by(id=cash["evidence_id"]).one().payload["transactions"]


def test_missing_cashflow_evidence_and_failed_stress_prevent_model_prediction(pipeline):
    prep,pred,_=pipeline
    raw=workflow.LoanDecisionOrchestrator().evaluate_application(application())
    assert raw["decision"]=="REVIEW_REQUIRED" and "CASHFLOW_REVIEW_REQUIRED" in raw["decision_record"]["reason_codes"]
    pred.assert_not_called();prep.assert_not_called()


def test_cashflow_stress_failure_opens_review_case_and_includes_reason_codes(imported,pipeline):
    client,data,*_=imported;data["requested_amount_inr"]=1000000
    response=client.post("/api/v1/evaluate",json=data).json()
    cash=response["decision_record"]["cashflow_assessment"]
    assert response["decision"]=="REVIEW_REQUIRED" and "CASHFLOW_COMBINED_FAILED" in cash["reason_codes"]
    pipeline[1].assert_not_called()
    case=client.get("/api/v1/review-cases/"+response["decision_record"]["application_id"]).json()
    assert case["status"]=="OPEN" and case["response"]==response


def test_revocation_blocks_new_processing_and_human_approval(imported,pipeline):
    client,data,doc,consent,_=imported
    public=client.post("/api/v1/evaluate",json=data).json();identifier=public["decision_record"]["application_id"]
    def action(operation,version):
        return client.post(f"/api/v1/review-cases/{identifier}/actions",json={"request_id":uuid.uuid4().hex,
            "expected_version":version,"action":operation,"justification":"Reviewed all current evidence.","reason_codes":["EVIDENCE_REVIEWED"]})
    assert action("CLAIM",1).status_code==200
    endpoint="/api/v1/cashflow/consents/"+consent["consent_id"]+"/revoke"
    revoked=client.post(endpoint)
    assert revoked.status_code==200 and revoked.json()["version"]==2
    assert client.post(endpoint).json()==revoked.json()
    assert action("ACCEPT",2).status_code==409
    assert assess_cashflow(data)[0].status=="REVIEW_REQUIRED"
    response=client.post("/api/v1/evaluate",json=data).json()
    assert response["decision"]=="REVIEW_REQUIRED"
    assert "CASHFLOW_CONSENT_REVOKED" in response["decision_record"]["reason_codes"]
    # A revocation never rewrites the historical assessment or its audit snapshot.
    assert client.get(f"/api/v1/applications/{identifier}/decision").json()==public


def test_revocation_during_inference_fences_final_response_to_review(imported,pipeline,monkeypatch):
    client,data,doc,consent,_=imported
    prediction=pipeline[1]
    def revoke_after_assessment(*args):
        with SessionLocal() as db:
            row=db.query(CashflowConsent).filter_by(id=consent["consent_id"]).one()
            row.revoked_at=datetime.utcnow();row.version+=1;db.commit()
        return .1,Mock(),"sha256:fixture-model"
    prediction.side_effect=revoke_after_assessment
    response=client.post("/api/v1/evaluate",json=data)
    assert response.status_code==200,response.text
    assert response.json()["decision"]=="REVIEW_REQUIRED"
    assert "CASHFLOW_CONSENT_CHANGED" in response.json()["decision_record"]["reason_codes"]


@pytest.mark.parametrize("field,value",[("borrower_subject_id","wrong"),("_tenant_id","other-tenant"),("cashflow_evidence_id","unknown")])
def test_evidence_references_are_subject_and_tenant_scoped(imported,pipeline,field,value):
    _,data,*_=imported;data[field]=value
    assert assess_cashflow(data)[0].status=="REVIEW_REQUIRED"


def test_client_cannot_spoof_trusted_tenant_context(imported,pipeline):
    client,data,*_=imported;data["_tenant_id"]="other-tenant"
    response=client.post("/api/v1/evaluate",json=data)
    assert response.status_code==200 and response.json()["decision"]=="APPROVED"
    with SessionLocal() as db:
        case=db.query(ReviewCase).filter_by(application_id=response.json()["decision_record"]["application_id"]).one()
        assert case.application_data["_tenant_id"]==case.tenant_id=="test-tenant"


def test_ingestion_rejects_tampering_wrong_account_and_invalid_attestation(imported):
    client,data,doc,consent,receipt=imported
    body=doc.model_dump(mode="json");body["transactions"][0]["amount_inr"]+=1
    assert client.post("/api/v1/cashflow/statements",json=body,headers={"X-Provider-Signature":provider_signature(doc,SECRET)}).status_code==422
    altered=doc.model_copy(update={"account_refs":("wrong",),"transactions":(),"provider_statement_id":uuid.uuid4().hex})
    assert client.post("/api/v1/cashflow/statements",json=altered.model_dump(mode="json"),headers={"X-Provider-Signature":provider_signature(altered,SECRET)}).status_code==422
    assert client.post("/api/v1/cashflow/consents",json=receipt.model_dump(mode="json"),headers={"X-Consent-Signature":"0"*64}).status_code==422
    reused=doc.model_copy(update={"transactions":()})
    assert client.post("/api/v1/cashflow/statements",json=reused.model_dump(mode="json"),headers={"X-Provider-Signature":provider_signature(reused,SECRET)}).status_code==409


def test_revoked_consent_cannot_ingest_and_other_tenant_cannot_read_or_revoke(imported):
    client,data,doc,consent,_=imported
    endpoint="/api/v1/cashflow/consents/"+consent["consent_id"]
    app.dependency_overrides[authenticated_principal]=lambda:Principal("other","other-tenant",("integrator","reviewer"))
    assert client.get(endpoint).status_code==404 and client.post(endpoint+"/revoke").status_code==404
    app.dependency_overrides[authenticated_principal]=lambda:Principal("test-user","test-tenant",("integrator",))
    assert client.post(endpoint+"/revoke").status_code==200
    doc=doc.model_copy(update={"provider_statement_id":uuid.uuid4().hex})
    assert client.post("/api/v1/cashflow/statements",json=doc.model_dump(mode="json"),headers={"X-Provider-Signature":provider_signature(doc,SECRET)}).status_code==422


def test_expired_consent_and_corrupt_stored_statement_fail_closed(imported,pipeline):
    _,data,doc,consent,_=imported
    with SessionLocal() as db:
        row=db.query(CashflowEvidence).filter_by(id=data["cashflow_evidence_id"]).one()
        corrupt=copy.deepcopy(row.payload);corrupt["coverage_complete"]=False;row.payload=corrupt;db.commit()
    assert assess_cashflow(data)[0].status=="REVIEW_REQUIRED"
    with SessionLocal() as db:
        db.query(CashflowEvidence).filter_by(id=data["cashflow_evidence_id"]).update({"payload":doc.model_dump(mode="json")})
        db.query(CashflowConsent).filter_by(id=consent["consent_id"]).update({"expires_at":datetime.utcnow()-timedelta(seconds=1)})
        db.commit()
    assert assess_cashflow(data)[0].status=="REVIEW_REQUIRED"


def test_new_automated_record_rejects_missing_cashflow_or_failed_stress(imported,pipeline):
    _,data,*_=imported
    raw=workflow.LoanDecisionOrchestrator().evaluate_application(data)
    assert raw["decision"]=="APPROVED"
    record=raw["decision_record"]
    with pytest.raises(ValidationError):parse_record({**record,"cashflow_assessment":None})
    altered=copy.deepcopy(record);altered["cashflow_assessment"]["stress_tests"][0]["passes"]=False
    with pytest.raises(ValidationError):parse_record(altered)


def test_cashflow_policy_binding_mismatch_requires_review(imported,pipeline,monkeypatch):
    _,data,*_=imported
    monkeypatch.setattr(rag_agent,"retrieve_feature_guidelines",lambda *args,**kwargs:guidelines())
    raw=workflow.LoanDecisionOrchestrator().evaluate_application(data)
    assert raw["decision"]=="REVIEW_REQUIRED"
    pipeline[1].assert_not_called()


def test_recent_fetch_cannot_hide_outdated_transaction_coverage():
    cash=analyze(statement(coverage_end="2026-12-01"),application(),limits(),now=FIXED)
    assert "STALE_OR_FUTURE_STATEMENT" in cash.reason_codes


def test_verified_financial_values_recompute_ratios_and_reach_model(imported,pipeline,monkeypatch):
    _,data,*_=imported
    data.update(monthly_income_inr=104000,existing_monthly_obligations_inr=9950)
    from rules.rule_engine import evaluate_hard_constraints
    recheck=Mock(side_effect=evaluate_hard_constraints)
    monkeypatch.setattr(workflow,"evaluate_hard_constraints",recheck)
    raw=workflow.LoanDecisionOrchestrator().evaluate_application(data)
    assert raw["decision"]=="APPROVED"
    model_input=pipeline[0].call_args.args[0]
    assert model_input["monthly_income_inr"]==100000 and model_input["existing_monthly_obligations_inr"]==10000
    assert model_input["foir_total_obligations_pct"]==pytest.approx((10000+model_input["proposed_emi_inr"])/1000)
    assert recheck.call_count==2
    assert recheck.call_args.args[0]["monthly_income_inr"]==100000


def test_current_partial_month_expense_increase_is_retained():
    payload=statement().model_dump(mode="json")
    payload["transactions"].append({**payload["transactions"][2],"transaction_id":"new-expense",
        "posted_on":"2026-12-10","amount_inr":60000})
    cash=analyze(Statement.model_validate(payload),application(),limits(),now=FIXED)
    assert cash.living_expenses_inr==60000
    assert cash.monthly_summary[-1].complete_month is False
    assert cash.monthly_summary[-1].observed_expenses_inr==60000


def test_soft_policy_evaluates_verified_financial_values(imported,pipeline,monkeypatch):
    _,data,*_=imported
    data.update(monthly_income_inr=104000,existing_monthly_obligations_inr=9950)
    original=workflow.check_rbi_compliance
    soft=Mock(side_effect=original)
    monkeypatch.setattr(workflow,"check_rbi_compliance",soft)
    assert workflow.LoanDecisionOrchestrator().evaluate_application(data)["decision"]=="APPROVED"
    assert soft.call_count==1
    supplied=soft.call_args.args[0]
    assert supplied["monthly_income_inr"]==100000 and supplied["existing_monthly_obligations_inr"]==10000


def test_cashflow_aggregate_evidence_is_deeply_immutable():
    cash=analyze(statement(),application(),limits(),now=FIXED)
    with pytest.raises(ValidationError):cash.monthly_summary[0].recurring_income_inr=999999
    with pytest.raises(ValidationError):cash.recurring_obligations[0].conservative_payment_inr=0


def test_review_corrected_evidence_rechecks_cashflow_and_accepts_with_lineage(imported,pipeline):
    client,data,*_=imported
    original=client.post("/api/v1/evaluate",json={**data,"cashflow_evidence_id":"missing"}).json()
    identifier=original["decision_record"]["application_id"]
    endpoint=f"/api/v1/review-cases/{identifier}"
    def body(version,**extra):
        return {"request_id":uuid.uuid4().hex,"expected_version":version,
            "justification":"Verified new consented statement and corrected evidence.",
            "reason_codes":["CASHFLOW_EVIDENCE_UPDATED"],"evidence_refs":[data["cashflow_evidence_id"]],**extra}
    assert client.post(endpoint+"/actions",json=body(1,action="CLAIM")).status_code==200
    wrong_subject=client.post(endpoint+"/reevaluate",json=body(2,application={**data,"borrower_subject_id":"different-borrower"}))
    assert wrong_subject.status_code==409
    corrected=client.post(endpoint+"/reevaluate",json=body(2,application=data))
    assert corrected.status_code==200,corrected.text
    assert corrected.json()["response"]["decision"]=="APPROVED"
    accepted=client.post(endpoint+"/actions",json=body(3,action="ACCEPT"))
    assert accepted.status_code==200,accepted.text
    current=accepted.json()["response"]
    assert current["decision"]=="APPROVED" and current["decision_record"]["decision_source"]=="HUMAN"
    detail=client.get(endpoint).json()
    assert detail["original_response"]==original
    assert [e["action"] for e in detail["events"]]==["CLAIM","REEVALUATE","ACCEPT"]
    assert current["decision_record"]["cashflow_assessment"]==corrected.json()["response"]["decision_record"]["cashflow_assessment"]


def test_cashflow_routes_enforce_read_and_write_roles(imported):
    client,_,doc,consent,receipt=imported
    app.dependency_overrides[authenticated_principal]=lambda:Principal("auditor","test-tenant",("auditor",))
    endpoint="/api/v1/cashflow/consents/"+consent["consent_id"]
    assert client.get(endpoint).status_code==200
    assert client.post(endpoint+"/revoke").status_code==403
    assert client.post("/api/v1/cashflow/consents",json=receipt.model_dump(mode="json"),headers={"X-Consent-Signature":provider_signature(receipt,SECRET)}).status_code==403
    assert client.post("/api/v1/cashflow/statements",json=doc.model_dump(mode="json"),headers={"X-Provider-Signature":provider_signature(doc,SECRET)}).status_code==403


def test_modified_signed_consent_scope_cannot_authorize_processing(imported,pipeline):
    _,data,_,consent,_=imported
    with SessionLocal() as db:
        db.query(CashflowConsent).filter_by(id=consent["consent_id"]).update({"subject_id":"new-subject"})
        db.commit()
    assert assess_cashflow(data)[0].status=="REVIEW_REQUIRED"


def test_naturally_expired_consent_has_actionable_reason_code(imported,pipeline,monkeypatch):
    _,data,*_=imported
    from utils import cashflow_store
    now=datetime.utcnow()+timedelta(days=2)
    class Later(datetime):
        @classmethod
        def utcnow(cls):return now
    monkeypatch.setattr(cashflow_store,"datetime",Later)
    result,_=assess_cashflow(data)
    assert result.status=="REVIEW_REQUIRED" and result.reason_codes==("CASHFLOW_CONSENT_EXPIRED",)
