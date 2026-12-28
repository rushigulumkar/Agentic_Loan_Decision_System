"""Start an isolated investor demo: python -m demo.run --port 8765."""
import argparse
import hashlib
import json
import os
import secrets
import uuid
from pathlib import Path
from datetime import datetime,timezone,timedelta,date


def configure(*,hosted=False):
    if hosted:
        from demo.hosted import deployment_settings
        settings=deployment_settings()
        hostname=settings["hostname"]
    root=Path(__file__).resolve().parents[1]
    session=root/"data"/"investor-demo"/uuid.uuid4().hex
    session.mkdir(parents=True,exist_ok=False)
    # Dedicated process and fresh DB. Never load or connect to the user's .env DB.
    import dotenv
    dotenv.load_dotenv=lambda *a,**k:False
    for name in list(os.environ):
        if name=="DATABASE_URL" or any(term in name for term in ("API_KEY","HF_TOKEN","HUGGINGFACE","CHROMA_CLOUD")):
            os.environ.pop(name,None)
    token=secrets.token_urlsafe(32);provider_key=secrets.token_urlsafe(48)
    os.environ.update(ENVIRONMENT="production" if hosted else "development",SQLITE_PATH=str(session/"demo.db"),
        POLICY_LENDER_ID="synthetic-demo-lender",POLICY_LENDER_TYPE="NBFC",POLICY_JURISDICTION="IN",
        POLICY_SNAPSHOT_PATH=str(session/"policy.json"),APPLICANT_TENANT_ID="synthetic-investor-demo",CASHFLOW_PROVIDER_KEYS=json.dumps({"synthetic-demo-provider":provider_key}),
        CORS_ORIGINS="",LOAN_API_IDENTITIES=json.dumps([{"token_sha256":hashlib.sha256(token.encode()).hexdigest(),
            "user_id":"investor-demo-operator","tenant_id":"synthetic-investor-demo",
            "roles":["integrator","reviewer","supervisor","auditor"]}]))
    allowed_hosts=["127.0.0.1","localhost","testserver"]
    if hosted:
        allowed_hosts.append(hostname)
    os.environ["ALLOWED_HOSTS"]=",".join(allowed_hosts)
    os.environ["PD_RELEASE_ROOT"]=str(session/"pd-releases")
    from pipeline.synthetic_pd import build_demo_release
    release,release_checksum,reference_data,validation=build_demo_release(session/"pd-training")
    from monitoring.contracts import MonitorPolicy
    # Drift needs at least 150 scored applications (window of 200): with 80, unchanged data
    # raised a false drift alarm about 30% of the time; at 150-200 it is under 0.5%.
    policy=MonitorPolicy(version="SYNTHETIC-DEMO-1",minimum_reference=40,minimum_window=150,minimum_group=10,
        numeric_features=tuple(f["name"] for f in release.feature_specs),
        minimum_outcomes=10,maximum_window=200,refresh_every=20,
        # Reports refresh only after 20 new applications, so a quiet demo that stays awake would go
        # stale at the default 24 hours and send everyone to review. 720 hours is the schema maximum.
        maximum_report_age_hours=720,group_dimensions=("gender",),
        review_out_of_range=True,outcome_horizon_months=release.outcome_definition.horizon_months,
        outcome_dpd_threshold=release.outcome_definition.dpd_threshold)
    from rules.policy_evidence import Citation,Binding,Snapshot,digest
    from rules.rule_engine import load_rules
    rules=load_rules(str(root/"rules/rule_base.yaml"))
    values={k:v for k,v in rules.products["personal"].model_dump(mode="json").items() if v is not None}
    values.update(AML_PEP_POLICY=rules.global_rules.AML_PEP_POLICY,
        CASHFLOW_LIMITS=json.loads((root/"rules/cashflow_policy.json").read_text()),
        MONITORING_LIMITS=policy.model_dump(mode="json"))
    from agents.cashflow import Limits
    values["CASHFLOW_LIMITS"]=Limits.model_validate(values["CASHFLOW_LIMITS"]).model_dump(mode="json")
    values["PD_DECISION_POLICY"]={"release_sha256":release_checksum,"pd_threshold":release.pd_threshold,
        "outcome_definition":release.outcome_definition.model_dump(),"score_semantics":"DEFAULT_PROBABILITY"}
    from agents.recourse import load_policy
    values["RECOURSE_LIMITS"]=load_policy().products["personal"].model_dump(mode="json")
    quote="Synthetic demonstration thresholds only. No lender approval, RBI attribution or real lending performance is asserted."
    citation=Citation(evidence_id="SYNTHETIC-DEMO-POLICY",document_id="synthetic-demo-policy",version="1",
        source_type="LENDER_POLICY",issuer="Synthetic demo lender",title="Illustrative demo control profile",
        source_uri="urn:synthetic-demo:policy",document_sha256=hashlib.sha256(quote.encode()).hexdigest(),locator="Demo scenario controls",
        quote=quote,effective_from=date(2000,1,1),products=("personal",),jurisdiction="IN",lender_types=("NBFC",),
        lender_id="synthetic-demo-lender",review_status="APPROVED",published_on=date(2000,1,1),
        reviewed_by="synthetic-fixture-setup",reviewed_on=date(2000,1,1))
    bindings=tuple(Binding(binding_id="demo-"+name,rule=name,product="personal",source_type="LENDER_POLICY",
        value_sha256=digest(value),evidence_ids=(citation.evidence_id,),review_status="APPROVED",
        reviewed_by="synthetic-fixture-setup",reviewed_on=date(2000,1,1)) for name,value in values.items())
    snapshot=Snapshot(citations=(citation,),bindings=bindings)
    (session/"policy.json").write_text(json.dumps({"snapshot":snapshot.model_dump(mode="json"),
        "snapshot_sha256":digest(snapshot.model_dump(mode="json"))}),encoding="utf-8")
    return {"token":token,"provider_key":provider_key,"policy":policy,"session":session,"release":release,"release_checksum":release_checksum,"reference_data":reference_data,
        "hosted":hosted,"allowed_hosts":allowed_hosts}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765)
    args=parser.parse_args()
    context=configure()
    from demo.server import create_app
    import uvicorn
    print(f"Loan Intelligence · synthetic demo  Borrower: http://127.0.0.1:{args.port}/apply/  Manager: http://127.0.0.1:{args.port}/manager/")
    print("Fresh isolated session; no bank connection or production credentials are used.")
    uvicorn.run(create_app(context),host="127.0.0.1",port=args.port,log_level="warning")


if __name__=="__main__":main()
