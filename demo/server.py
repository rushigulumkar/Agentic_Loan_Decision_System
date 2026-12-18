"""Explicit synthetic demo adapters, absent from the live lending app."""
import functools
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
from demo.identity import synthetic_identity,demo_pan

TENANT="synthetic-investor-demo"


@functools.lru_cache(maxsize=1)
def gate_limits():
    from pathlib import Path
    from rules.rule_engine import load_rules
    from agents.cashflow import Limits
    root=Path(__file__).resolve().parents[1]
    return (load_rules(str(root/"rules/rule_base.yaml")).products["personal"],
            Limits.model_validate(json.loads((root/"rules/cashflow_policy.json").read_text())))


def reaches_model(row):
    """True when an application passes the gates in front of the model: the personal-loan
    lending rules and the four cash-flow stress scenarios, using the same rule files."""
    rules,limits=gate_limits()
    if row["bureau_score"]<rules.BUREAU_MIN or row["foir_total_obligations_pct"]>rules.FOIR_MAX*100:return False
    living=max(row["essential_monthly_expenses_inr"],limits.living_expense_floor_inr)
    for shock,bump in ((0,0),(limits.income_shock_pct,0),(0,limits.rate_shock_percentage_points),
                       (limits.income_shock_pct,limits.rate_shock_percentage_points)):
        monthly=(row["interest_rate_annual_pct"]+bump)/1200;months=row["tenure_months"]
        emi=row["requested_amount_inr"]/months if monthly==0 else row["requested_amount_inr"]*monthly/-math.expm1(-months*math.log1p(monthly))
        income=row["monthly_income_inr"]*(1-shock/100)
        if income-row["existing_monthly_obligations_inr"]-living-emi<limits.minimum_surplus_inr:return False
        if (row["existing_monthly_obligations_inr"]+emi)/income*100>limits.maximum_foir_pct:return False
    return True


def portfolio(context,limit=None):
    """Scored applications from the full validation period (2020); ``limit`` takes the first N."""
    import pandas as pd
    from serving.service import read_release
    release,checksum,bundle=read_release(context["release"].release_id,data_mode="SYNTHETIC_DEMO")
    frame=pd.read_csv(context["reference_data"])
    frame=frame[frame["application_date"].str.startswith("2020-")]
    # Monitoring compares applicants the model actually scores: those who pass the lending rules
    # and the affordability stress test. Build the reference from the same population so normal
    # traffic isn't flagged as drift.
    frame=frame[frame.apply(reaches_model,axis=1)]
    if limit:frame=frame.iloc[:limit]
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


SEEDS=(
    {"full_name":"Aarav Mehta","gender":"Male","pan":(790,830,"AAAPM"),"bank":True,
     "money":(100000,10000,24000),"loan":(300000,36)},
    {"full_name":"Diya Rao","gender":"Female","pan":(790,830,"BBBPR"),"bank":True,
     "money":(100000,10000,55000),"loan":(300000,36)},
    {"full_name":"Kabir Shah","gender":"Male","pan":(720,724,"CCCPS"),"bank":True,
     "money":(100000,10000,24000),"loan":(600000,24)},
    {"full_name":"Meera Iyer","gender":"Female","pan":(790,830,"DDDPI"),"bank":False,
     "money":(90000,5000,25000),"loan":(250000,36)},
)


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
            # The approved reference is the whole validation period (2,000 applications), so the
            # per-applicant range check covers what the model was validated on, not an 80-row sample.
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
                db.add(dep);db.flush();add_samples(db,reference[:200],"DEMO-REFERENCE")
                run_monitoring(db,dep);db.commit()
            # Seed real end-to-end applications through the borrower page API, alongside the
            # labelled historical monitoring fixtures. No fabricated API success responses are used.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver",timeout=60) as client:
                context["seeded_applicants"]=[]
                for index,seed in enumerate(SEEDS):
                    income,emis,expenses=seed["money"];amount,tenure=seed["loan"]
                    figures={"monthly_income_inr":income,"existing_monthly_obligations_inr":emis,"essential_monthly_expenses_inr":expenses}
                    link=None
                    if seed["bank"]:
                        linked=await client.post("/api/v1/applicant/bank-link",json={**figures,"consent":True})
                        if linked.status_code!=200:raise RuntimeError("Demo seed bank link failed: "+linked.text)
                        link=linked.json()["link_id"]
                    result=await client.post("/api/v1/applicant/applications",json={**figures,"request_key":"demo-seed-"+str(index),
                        "full_name":seed["full_name"],"age_years":35,"gender":seed["gender"],"pin_code":"400001",
                        "employment_type":"salaried","id_type":"PAN","id_number":demo_pan(*seed["pan"]),"pep":False,
                        "kfs_acknowledged":True,"bank_link_id":link,"requested_amount_inr":amount,"tenure_months":tenure})
                    if result.status_code!=200:raise RuntimeError("Demo seed application failed: "+result.text)
                    body=result.json()
                    context["seeded_applicants"].append({"name":seed["full_name"],"application_id":body["application_id"],
                        "pin":body["pin"],"status":body["status"]["status"]})
                print("Seeded borrower logins (synthetic):",", ".join(f"{x['name']} {x['application_id']} PIN {x['pin']}" for x in context["seeded_applicants"]),flush=True)
            yield
    app.router.lifespan_context=lifespan

    async def synthetic_bank(tenant,subject,figures):
        """Signed synthetic consent + 3 months of statements mirroring the declared figures."""
        from api.routes.cashflow import Grant
        if tenant!=TENANT:raise ValueError("Synthetic demo tenant required")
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
                for category,direction,amount,party in (("SALARY","CREDIT",figures["monthly_income_inr"],"synthetic-employer"),
                    ("DEBT_PAYMENT","DEBIT",figures["existing_monthly_obligations_inr"],"synthetic-creditor"),
                    ("ESSENTIAL","DEBIT",figures["essential_monthly_expenses_inr"],"synthetic-expenses")):
                    if amount>0:transactions.append({"transaction_id":f"{index}-{category}","account_ref":"synthetic-account",
                        "posted_on":day.isoformat(),"category":category,"direction":direction,"amount_inr":amount,"counterparty_ref":party})
            statement=Statement(provider_id="synthetic-demo-provider",provider_statement_id=uuid.uuid4().hex,tenant_id=TENANT,
                subject_id=subject,consent_id=response.json()["consent_id"],account_refs=("synthetic-account",),
                coverage_start=start,coverage_end=now.date(),fetched_at=datetime.now(timezone.utc),coverage_complete=True,transactions=transactions)
            response=await client.post("/api/v1/cashflow/statements",json=statement.model_dump(mode="json"),
                headers={"X-Provider-Signature":provider_signature(statement,context["provider_key"])})
            if response.status_code!=200:raise HTTPException(503,"Synthetic statement could not be recorded")
            return response.json()["evidence_id"]

    from api.portal import Connectors
    app.state.applicant_connectors=Connectors(link_bank=synthetic_bank,verify_identity=synthetic_identity,mode="SYNTHETIC_DEMO")

    @app.get("/demo/session")
    def session(response:Response):
        response.headers["Cache-Control"]="no-store"
        return {"mode":"SYNTHETIC_DEMO","hosted":bool(context.get("hosted")),"token":context["token"],"tenant":TENANT,
            "notice":("Public shared demo: use fictional information only; data resets on restart. " if context.get("hosted") else "")+
                "All borrowers, bank statements, policies, scores and portfolio samples are synthetic. No production lending validation or RBI certification is claimed.",
            "cohort_note":"Monitoring includes 200 manufactured historical samples plus this demo session's applications.",
            "seeded_applicants":context.get("seeded_applicants",[])}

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
        data["cashflow_evidence_id"]=await synthetic_bank(TENANT,subject,data)
        return {"application":data,"data_mode":"SYNTHETIC_DEMO"}

    @app.post("/demo/cohort/{scenario}")
    def replay_cohort(scenario:Literal["shift","recovery"],principal:Principal=Depends(require("supervisor"))):
        if principal.tenant_id!=TENANT:raise HTTPException(403,"Synthetic demo tenant required")
        samples=portfolio(context,200)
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
