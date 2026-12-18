import hashlib
import json
import uuid
from unittest.mock import Mock
import pytest
from fastapi.testclient import TestClient
from api.app import app
from api.auth import authenticated_principal
from api.routes import evaluate as route
from agents.decision_engine import DecisionCheck, REQUIRED_CHECKS, finalize_decision, project_record, review_response
from utils.db_utils import SessionLocal, LoanDecisionLog
from utils.review_models import ReviewCase, ReviewEvent, EvaluationRequest


@pytest.fixture
def access(test_principal,monkeypatch):
    from serving import service as serving_service
    from utils import cashflow_store
    from monitoring import service as monitoring_service
    monkeypatch.setattr(serving_service,"fence_model",lambda *a,**k:None)
    monkeypatch.setattr(serving_service,"guard_response",lambda db,tenant,data,response:response)
    monkeypatch.setattr(cashflow_store,"fence_assessment",lambda *a,**k:None)
    monkeypatch.setattr(monitoring_service,"fence_assessment",lambda *a,**k:None)
    monkeypatch.setattr(monitoring_service,"guard_response",lambda db,tenant,data,response:response)
    app.dependency_overrides.pop(authenticated_principal,None)
    identities=[]
    roles={"service":("A",["integrator"]),"reviewer":("A",["reviewer"]),"second":("A",["reviewer"]),
           "supervisor":("A",["supervisor"]),"auditor":("A",["auditor"]),"other":("B",["integrator","reviewer","supervisor"])}
    for name,(tenant,permissions) in roles.items():
        identities.append({"token_sha256":hashlib.sha256(name.encode()).hexdigest(),"user_id":name,"tenant_id":tenant,"roles":permissions})
    monkeypatch.setenv("LOAN_API_IDENTITIES",json.dumps(identities))
    def headers(name="service",key=None):
        h={"Authorization":"Bearer "+name}
        if key:h["Idempotency-Key"]=key
        return h
    return TestClient(app),headers


@pytest.fixture
def payload():
    return {"loan_type":"personal","requested_amount_inr":300000,"tenure_months":36}


def automatic(data,p=.9):
    from tests.pd_fixtures import automatic as modern
    return modern(data,p)


def create(access,payload,monkeypatch,recommendation="REVIEW_REQUIRED",key=None):
    client,headers=access
    fn=Mock(side_effect=lambda data: review_response(data["application_id"],"MISSING_EVIDENCE","Evidence needs review") if recommendation=="REVIEW_REQUIRED" else automatic(data,.9 if recommendation=="APPROVED" else .1))
    monkeypatch.setattr(route,"_get_orchestrator",lambda: type("Orchestrator",(),{"evaluate_application":staticmethod(fn)})())
    response=client.post("/api/v1/evaluate",json=payload,headers=headers(key=key))
    assert response.status_code==200,response.text
    return response.json(),fn


def action(access,app_id,role,version,operation,**extra):
    client,headers=access
    body={"request_id":uuid.uuid4().hex,"expected_version":version,"action":operation,
          "justification":"Reviewed application evidence carefully.","reason_codes":["DOCUMENT_REVIEW"],"evidence_refs":["doc:verified-1"],**extra}
    return client.post(f"/api/v1/review-cases/{app_id}/actions",json=body,headers=headers(role)),body


def test_authentication_and_roles_fail_closed(access,payload,monkeypatch):
    client,h=access
    assert client.post("/api/v1/evaluate",json=payload).status_code==401
    assert client.get("/api/v1/review-cases",headers={"Authorization":"Bearer invalid"}).status_code==401
    assert client.post("/api/v1/evaluate",json=payload,headers=h("reviewer")).status_code==403
    assert client.get("/api/v1/review-cases",headers=h()).status_code==403
    monkeypatch.delenv("LOAN_API_IDENTITIES")
    assert client.get("/api/v1/review-cases",headers=h("reviewer")).status_code==503


def test_case_evidence_and_tenant_isolation(access,payload,monkeypatch):
    public,_=create(access,payload,monkeypatch)
    client,h=access;identifier=public["decision_record"]["application_id"]
    detail=client.get("/api/v1/review-cases/"+identifier,headers=h("auditor"))
    assert detail.status_code==200
    assert detail.json()["original_response"]==public
    assert detail.json()["reason_codes"]==["MISSING_EVIDENCE"]
    assert client.get("/api/v1/review-cases/"+identifier,headers=h("other")).status_code==404
    assert client.get("/api/v1/applications/"+identifier+"/decision",headers=h("other")).status_code==404
    assert identifier not in str(client.get("/api/v1/history",headers=h("other")).json())
    assert action(access,identifier,"auditor",1,"CLAIM")[0].status_code==403


def test_claim_conflicts_request_information_and_stale_versions(access,payload,monkeypatch):
    public,_=create(access,payload,monkeypatch);identifier=public["decision_record"]["application_id"]
    assert action(access,identifier,"reviewer",1,"CLAIM")[0].status_code==200
    assert action(access,identifier,"second",2,"CLAIM")[0].status_code==409
    assert action(access,identifier,"reviewer",1,"REQUEST_INFORMATION")[0].status_code==409
    response,_=action(access,identifier,"reviewer",2,"REQUEST_INFORMATION")
    assert response.json()["status"]=="INFORMATION_REQUIRED"
    assert action(access,identifier,"reviewer",3,"ACCEPT")[0].status_code==409
    assert action(access,identifier,"reviewer",3,"RELEASE")[0].json()["status"]=="OPEN"


def test_accept_recommendation_and_exact_action_replay(access,payload,monkeypatch):
    original,_=create(access,payload,monkeypatch,"APPROVED");identifier=original["decision_record"]["application_id"]
    action(access,identifier,"reviewer",1,"CLAIM")
    response,body=action(access,identifier,"reviewer",2,"ACCEPT")
    assert response.status_code==200,response.text
    current=response.json()["response"]
    assert current["decision"]=="APPROVED"
    assert current["decision_record"]["decision_source"]=="HUMAN"
    assert current["decision_record"]["human_review"]["actor"]=="reviewer"
    client,h=access
    assert client.post(f"/api/v1/review-cases/{identifier}/actions",json=body,headers=h("reviewer")).json()==response.json()
    assert client.get(f"/api/v1/applications/{identifier}/decision",headers=h()).json()==current
    with SessionLocal() as db:
        assert db.query(LoanDecisionLog).filter_by(application_id=identifier).one().raw_response==original
        assert db.query(ReviewEvent).filter_by(application_id=identifier).count()==2
        assert db.query(ReviewCase).filter_by(application_id=identifier).one().current_response==current


def test_override_requires_supervisor_and_completed_checks_for_approval(access,payload,monkeypatch):
    original,_=create(access,payload,monkeypatch);identifier=original["decision_record"]["application_id"]
    action(access,identifier,"reviewer",1,"CLAIM")
    assert action(access,identifier,"reviewer",2,"OVERRIDE",decision="REJECTED")[0].status_code==403
    action(access,identifier,"reviewer",2,"RELEASE")
    action(access,identifier,"supervisor",3,"CLAIM")
    assert action(access,identifier,"supervisor",4,"OVERRIDE",decision="APPROVED")[0].status_code==409
    response,_=action(access,identifier,"supervisor",4,"OVERRIDE",decision="REJECTED")
    assert response.status_code==200,response.text
    assert response.json()["response"]["decision"]=="REJECTED"
    assert "HUMAN_OVERRIDE" in response.json()["response"]["decision_record"]["reason_codes"]


def test_supervisor_can_override_model_threshold_without_faking_score(access,payload,monkeypatch):
    original,_=create(access,payload,monkeypatch,"REJECTED");identifier=original["decision_record"]["application_id"]
    action(access,identifier,"supervisor",1,"CLAIM")
    response,_=action(access,identifier,"supervisor",2,"OVERRIDE",decision="APPROVED")
    assert response.status_code==200,response.text
    assert response.json()["response"]["default_probability"]==.9
    assert response.json()["response"]["decision"]=="APPROVED"


def test_reevaluation_preserves_lineage_and_allows_acceptance(access,payload,monkeypatch):
    original,_=create(access,payload,monkeypatch);identifier=original["decision_record"]["application_id"]
    action(access,identifier,"reviewer",1,"CLAIM")
    monkeypatch.setattr(route,"_get_orchestrator",lambda:type("Orchestrator",(),{"evaluate_application":staticmethod(automatic)})())
    client,h=access
    body={"request_id":uuid.uuid4().hex,"expected_version":2,"justification":"Verified corrected income documents.",
          "reason_codes":["EVIDENCE_CORRECTED"],"evidence_refs":["doc:income-2"],"application":payload}
    response=client.post(f"/api/v1/review-cases/{identifier}/reevaluate",json=body,headers=h("reviewer"))
    assert response.status_code==200,response.text
    assert response.json()["response"]["decision"]=="APPROVED"
    assert action(access,identifier,"reviewer",3,"ACCEPT")[0].status_code==200
    detail=client.get(f"/api/v1/review-cases/{identifier}",headers=h("auditor")).json()
    assert [e["action"] for e in detail["events"]]==["CLAIM","REEVALUATE","ACCEPT"]
    assert detail["original_response"]==original


def test_evaluation_idempotency_and_payload_conflicts(access,payload,monkeypatch):
    key=uuid.uuid4().hex
    original,fn=create(access,payload,monkeypatch,key=key)
    client,h=access
    assert client.post("/api/v1/evaluate",json=payload,headers=h(key=key)).json()==original
    assert fn.call_count==1
    assert client.post("/api/v1/evaluate",json={**payload,"requested_amount_inr":400000},headers=h(key=key)).status_code==409
    identifier=original["decision_record"]["application_id"]
    with SessionLocal() as db:
        assert db.query(LoanDecisionLog).filter_by(application_id=identifier).count()==1
        assert db.query(ReviewCase).filter_by(application_id=identifier).count()==1


def test_failed_audit_rolls_back_case_and_retry_completes_once(access,payload,monkeypatch):
    client,h=access;key=uuid.uuid4().hex
    monkeypatch.setattr(route,"_get_orchestrator",lambda:type("Orchestrator",(),{"evaluate_application":staticmethod(lambda d:review_response(d["application_id"],"MISSING","Missing evidence"))})())
    real=route.log_decision
    def fail(**kwargs):
        real(**kwargs)
        raise RuntimeError("simulated failure after audit flush")
    monkeypatch.setattr(route,"log_decision",fail)
    response=client.post("/api/v1/evaluate",json=payload,headers=h(key=key))
    assert response.status_code==503
    with SessionLocal() as db:
        pending=db.query(EvaluationRequest).filter_by(tenant_id="A",request_key=key).one()
        identifier=pending.application_id
        assert pending.status=="PENDING"
        assert db.query(ReviewCase).filter_by(application_id=identifier).count()==0
        assert db.query(LoanDecisionLog).filter_by(application_id=identifier).count()==0
    monkeypatch.setattr(route,"log_decision",real)
    assert client.post("/api/v1/evaluate",json=payload,headers=h(key=key)).status_code==200


def test_expired_evaluation_lease_fences_the_original_worker():
    from utils.evaluation_requests import reserve,complete
    from datetime import datetime,timedelta
    from fastapi import HTTPException
    key=uuid.uuid4().hex
    with SessionLocal() as first:
        original,old_owner=reserve(first,"lease-test",key,{"amount":100})
        with pytest.raises(HTTPException) as error:
            reserve(first,"lease-test",key,{"amount":100})
        assert error.value.status_code==409
        first.query(EvaluationRequest).filter_by(id=original.id).update({"lease_until":datetime.utcnow()-timedelta(seconds=1)})
        first.commit()
        with SessionLocal() as second:
            replacement,new_owner=reserve(second,"lease-test",key,{"amount":100})
            assert replacement.application_id==original.application_id
            assert new_owner!=old_owner
        with pytest.raises(HTTPException):complete(first,original,old_owner,{"invalid":"stale"})
        first.rollback()


def test_action_payload_and_identity_spoofing_are_rejected(access,payload,monkeypatch):
    original,_=create(access,payload,monkeypatch);identifier=original["decision_record"]["application_id"]
    client,h=access
    body={"request_id":uuid.uuid4().hex,"expected_version":1,"action":"CLAIM",
          "justification":"too short","reason_codes":["OK"]}
    assert client.post(f"/api/v1/review-cases/{identifier}/actions",json=body,headers=h("reviewer")).status_code==422
    body.update(justification="Reviewed the available evidence.",actor="supervisor")
    assert client.post(f"/api/v1/review-cases/{identifier}/actions",json=body,headers=h("reviewer")).status_code==422


def test_supervisor_takeover_is_audited_and_reviewers_cannot_steal(access,payload,monkeypatch):
    original,_=create(access,payload,monkeypatch);identifier=original["decision_record"]["application_id"]
    action(access,identifier,"reviewer",1,"CLAIM")
    assert action(access,identifier,"second",2,"TAKE_OVER")[0].status_code==403
    response,_=action(access,identifier,"supervisor",2,"TAKE_OVER")
    assert response.status_code==200
    assert response.json()["assignee"]=="supervisor"
    assert action(access,identifier,"reviewer",3,"REQUEST_INFORMATION")[0].status_code==409
    with SessionLocal() as db:
        event=db.query(ReviewEvent).filter_by(application_id=identifier,action="TAKE_OVER").one()
        assert event.actor=="supervisor" and event.justification
