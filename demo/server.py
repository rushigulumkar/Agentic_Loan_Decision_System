"""Explicit synthetic demo adapters, absent from the live lending app."""
import json
import math
import uuid
from contextlib import asynccontextmanager
from datetime import datetime,timedelta,timezone
from typing import Literal
import httpx
import numpy as np
from fastapi import Depends,HTTPException,Response,Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel,ConfigDict
from api.auth import Principal,require
from api.schemas import LoanApplicationRequest
from agents.cashflow import Statement,provider_signature,month_start_shift
from monitoring.metrics import build_baseline,group_values
from monitoring.service import run_monitoring
from rules.policy_evidence import digest

TENANT="synthetic-investor-demo"


def portfolio(context):
    import pandas as pd
    from serving.service import read_release
    release,checksum,bundle=read_release(context["release"].release_id,data_mode="SYNTHETIC_DEMO")
    frame=pd.read_csv(context["reference_data"])
    frame=frame[frame["application_date"].str.startswith("2020-")].iloc[:80]
    probabilities=bundle.predict_default_probability(frame)
    names=[f.name for f in bundle.feature_specs]
    result=[]
    for i,(_,source) in enumerate(frame.iterrows()):
        probability=float(probabilities[i]);recommends=probability<=release.pd_threshold
        result.append({"application_id":"synthetic-history-"+str(i),"decision_id":"SYNTHETIC-HISTORY-"+str(i),
            "features":{**{k:float(source[k]) for k in names},"employment_type":"salaried"},
            "groups":{"gender":source["gender"]},"probability":probability,"threshold":release.pd_threshold,
            "recommendation":recommends,"decision":"APPROVED" if recommends else "REJECTED",
            "score_semantics":"DEFAULT_PROBABILITY","decision_source":"AUTOMATED",
            "exposure_inr":float(source["requested_amount_inr"]),"defaulted":None,"data_mode":"SYNTHETIC_DEMO"})
    return result


class Preparation(BaseModel):
    model_config=ConfigDict(extra="forbid")
    application:LoanApplicationRequest
    scenario:Literal["healthy","affordability","missing_evidence","model_caution"]="healthy"


def create_app(context):
    from api.app import app
    from api.routes import evaluate
    from agents.orchestrator import LoanDecisionOrchestrator
    from demo.scorer import soft_compliance
    MODEL_VERSION="sha256:"+context["release"].artifact_sha256
    PREPROCESSING_VERSION=context["release"].preprocessing_version
    from utils.db_utils import SessionLocal
    from utils.review_models import MonitoringBaseline,MonitoringDeployment,MonitoringObservation,MonitoringSubject
    app.state.data_mode="SYNTHETIC_DEMO"
    evaluate._orchestrator=LoanDecisionOrchestrator(soft_compliance=soft_compliance,data_mode="SYNTHETIC_DEMO")
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=context.get("allowed_hosts",["127.0.0.1","localhost","testserver"]))
    if context.get("hosted"):
        @app.middleware("http")
        async def hosted_headers(request:Request,call_next):
            response=await call_next(request)
            response.headers["X-Robots-Tag"]="noindex, nofollow"
            response.headers["X-Content-Type-Options"]="nosniff"
            response.headers["Referrer-Policy"]="same-origin"
            if request.url.path.startswith(("/api/","/demo/")):
                response.headers["Cache-Control"]="no-store"
            return response
    original_lifespan=app.router.lifespan_context

    def add_samples(db,samples,prefix):
        now=datetime.utcnow()
        for i,source in enumerate(samples):
            identifier=prefix+"-"+uuid.uuid4().hex
            payload={**source,"application_id":identifier,"decision_id":identifier,"data_mode":"SYNTHETIC_DEMO"}
            db.add(MonitoringObservation(decision_id=identifier,tenant_id=TENANT,application_id=identifier,product="personal",
                model_version=MODEL_VERSION,preprocessing_version=PREPROCESSING_VERSION,observed_at=now+timedelta(microseconds=i),payload=payload))
            db.add(MonitoringSubject(application_id=identifier,tenant_id=TENANT,decision_id=identifier))
        db.flush()

    @asynccontextmanager
    async def lifespan(current):
        async with original_lifespan(current):
            reference=portfolio(context);now=datetime.now(timezone.utc)
            artifact=build_baseline(reference,context["policy"],version="SYNTHETIC-DEMO-REFERENCE-1",product="personal",
                model_version=MODEL_VERSION,preprocessing_version=PREPROCESSING_VERSION,score_semantics="DEFAULT_PROBABILITY",outcome_definition=context["release"].outcome_definition,
                source_ref="urn:synthetic-demo:manufactured-cohort",data_sha256=digest(reference),
                reference_start=now-timedelta(days=90),reference_end=now-timedelta(days=30),valid_until=now+timedelta(days=7))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver",
                headers={"Authorization":"Bearer "+context["token"]}) as activation_client:
                activated=await activation_client.post("/api/v1/models/pd/activate",json={"request_id":uuid.uuid4().hex,
                    "release_id":context["release"].release_id,"expected_generation":0,
                    "justification":"Activate a calibrated synthetic default-risk release for the isolated demo only.",
                    "evidence_ref":"urn:synthetic-demo:pd-validation"})
                if activated.status_code!=200:raise RuntimeError("PD demo activation failed: "+activated.text)
            with SessionLocal() as db:
                row=MonitoringBaseline(id=uuid.uuid4().hex,tenant_id=TENANT,version=artifact.version,
                    checksum=digest({"artifact":artifact.model_dump(mode="json"),"policy":context["policy"].model_dump(mode="json")}),
                    artifact=artifact.model_dump(mode="json"),policy=context["policy"].model_dump(mode="json"),
                    reviewed_by="synthetic-fixture-setup",evidence_ref="urn:synthetic-demo:reference",justification="Isolated manufactured demonstration cohort; no real lending evidence.")
                db.add(row);db.flush()
                dep=MonitoringDeployment(id=uuid.uuid4().hex,tenant_id=TENANT,product="personal",model_version=MODEL_VERSION,
                    preprocessing_version=PREPROCESSING_VERSION,baseline_id=row.id,generation=1)
                db.add(dep);db.flush();add_samples(db,reference,"DEMO-REFERENCE")
                run_monitoring(db,dep);db.commit()
            # Seed actual end-to-end API decisions alongside the labelled historical
            # monitoring fixtures. No fabricated API success responses are used.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver",
                headers={"Authorization":"Bearer "+context["token"]},timeout=60) as client:
                for index,scenario in enumerate(("healthy","affordability","model_caution")):
                    data={"loan_type":"personal","age_years":35,"bureau_score":720 if scenario=="model_caution" else 780,
                        "monthly_income_inr":100000,"existing_monthly_obligations_inr":10000,
                        "essential_monthly_expenses_inr":80000 if scenario=="affordability" else 24000,
                        "requested_amount_inr":600000 if scenario=="model_caution" else 300000,
                        "tenure_months":24 if scenario=="model_caution" else 36,"interest_rate_annual_pct":12,
                        "gender":"Female" if index%2 else "Male","pep_flag":False,"kfs_provided":True,
                        "ovd_provided":True,"ovd_type":"PAN","kyc_mode":"Offline","employment_type":"salaried",
                        "processing_fee_inr":1500,"other_charges_inr":0,"applicant_name":["Aarav Mehta","Diya Rao","Kabir Shah"][index]}
                    prepared=await client.post("/demo/prepare",json={"application":data,"scenario":scenario})
                    if prepared.status_code!=200:raise RuntimeError("Demo seed evidence failed: "+prepared.text)
                    result=await client.post("/api/v1/evaluate",json=prepared.json()["application"],headers={"Idempotency-Key":"demo-seed-"+str(index)})
                    if result.status_code!=200:raise RuntimeError("Demo seed evaluation failed: "+result.text)
            yield
    app.router.lifespan_context=lifespan

    @app.get("/demo/session")
    def session(response:Response):
        response.headers["Cache-Control"]="no-store"
        return {"mode":"SYNTHETIC_DEMO","hosted":bool(context.get("hosted")),"token":context["token"],"tenant":TENANT,
            "notice":("Public shared demo: use fictional information only; data resets on restart. " if context.get("hosted") else "")+
                "All borrowers, bank statements, policies, scores and portfolio samples are synthetic. No production lending validation or RBI certification is claimed.",
            "cohort_note":"Monitoring includes 80 manufactured historical samples plus this demo session's applications."}

    @app.post("/demo/prepare")
    async def prepare(body:Preparation,principal:Principal=Depends(require("integrator"))):
        if principal.tenant_id!=TENANT:raise HTTPException(403,"Synthetic demo tenant required")
        data=body.application.model_dump(mode="json",exclude_unset=True)
        if data.get("loan_type")!="personal":raise HTTPException(422,"The demo illustrates personal loans")
        if any(data.get(k) is None for k in ("monthly_income_inr","existing_monthly_obligations_inr","essential_monthly_expenses_inr")):
            raise HTTPException(422,"Declare income, obligations and living expenses")
        subject="synthetic-borrower-"+uuid.uuid4().hex
        data.update(borrower_subject_id=subject)
        if body.scenario=="missing_evidence":
            data.pop("cashflow_evidence_id",None)
            return {"application":data,"data_mode":"SYNTHETIC_DEMO"}
        from api.routes.cashflow import Grant
        now=datetime.now(timezone.utc);start=month_start_shift(now.date(),-3)
        receipt=Grant(request_id=uuid.uuid4().hex,tenant_id=TENANT,subject_id=subject,provider_id="synthetic-demo-provider",
            purpose="CREDIT_UNDERWRITING",consent_evidence_ref="urn:synthetic-demo:borrower-authorization",
            account_refs=["synthetic-account"],data_start=datetime.combine(start,datetime.min.time(),timezone.utc),
            data_end=datetime.combine(now.date(),datetime.min.time(),timezone.utc),expires_at=now+timedelta(days=1))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver",
            headers={"Authorization":"Bearer "+context["token"]}) as client:
            response=await client.post("/api/v1/cashflow/consents",json=receipt.model_dump(mode="json"),
                headers={"X-Consent-Signature":provider_signature(receipt,context["provider_key"])})
            if response.status_code!=200:raise HTTPException(503,"Synthetic receipt could not be recorded")
            transactions=[]
            for index in range(3):
                day=month_start_shift(start,index)+timedelta(days=3)
                for category,direction,amount,party in (("SALARY","CREDIT",data["monthly_income_inr"],"synthetic-employer"),
                    ("DEBT_PAYMENT","DEBIT",data["existing_monthly_obligations_inr"],"synthetic-creditor"),
                    ("ESSENTIAL","DEBIT",data["essential_monthly_expenses_inr"],"synthetic-expenses")):
                    if amount>0:transactions.append({"transaction_id":f"{index}-{category}","account_ref":"synthetic-account",
                        "posted_on":day.isoformat(),"category":category,"direction":direction,"amount_inr":amount,"counterparty_ref":party})
            statement=Statement(provider_id="synthetic-demo-provider",provider_statement_id=uuid.uuid4().hex,tenant_id=TENANT,
                subject_id=subject,consent_id=response.json()["consent_id"],account_refs=("synthetic-account",),
                coverage_start=start,coverage_end=now.date(),fetched_at=datetime.now(timezone.utc),coverage_complete=True,transactions=transactions)
            response=await client.post("/api/v1/cashflow/statements",json=statement.model_dump(mode="json"),
                headers={"X-Provider-Signature":provider_signature(statement,context["provider_key"])})
            if response.status_code!=200:raise HTTPException(503,"Synthetic statement could not be recorded")
            data["cashflow_evidence_id"]=response.json()["evidence_id"]
        return {"application":data,"data_mode":"SYNTHETIC_DEMO"}

    @app.post("/demo/cohort/{scenario}")
    def replay_cohort(scenario:Literal["shift","recovery"],principal:Principal=Depends(require("supervisor"))):
        if principal.tenant_id!=TENANT:raise HTTPException(403,"Synthetic demo tenant required")
        samples=portfolio(context)
        if scenario=="shift":
            for sample in samples:
                sample["features"]={**sample["features"],"bureau_score":725,"monthly_income_inr":70000}
                sample.update(probability=.85,recommendation=False,decision="REJECTED")
        with SessionLocal() as db:
            add_samples(db,samples,"DEMO-"+scenario.upper())
            dep=db.query(MonitoringDeployment).filter_by(tenant_id=TENANT).one()
            report=run_monitoring(db,dep);db.commit()
            return {"report":report.payload,"generation":dep.generation,"scenario":scenario,
                "notice":"Manufactured cohort replay. Recovery does not resolve latched alerts or approve cases."}
    return app
