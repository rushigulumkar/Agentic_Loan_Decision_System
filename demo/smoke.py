"""Exercise only a running local synthetic demo, never a production workspace.

python -m demo.smoke --url http://127.0.0.1:8765
"""
import argparse
import json
import uuid
import httpx
from demo.targets import validate_target, VERCEL_DEMO_HOST


def exercise(url,*,allow_hosted_demo=False):
    parsed,local=validate_target(url,allow_hosted_demo=allow_hosted_demo)
    with httpx.Client(base_url=url,timeout=90,trust_env=False) as client:
        session=client.get("/demo/session").json()
        if session.get("mode")!="SYNTHETIC_DEMO":raise ValueError("Refusing to change a non-demo workspace")
        if not local and session.get("hosted") is not True:raise ValueError("Refusing a non-hosted demo target")
        client.headers["Authorization"]="Bearer "+session["token"]
        def call(method,path,body=None,headers=None):
            response=client.request(method,path,json=body,headers=headers)
            if response.status_code!=200:raise AssertionError(f"{method} {path}: {response.status_code}: {response.text}")
            return response.json()
        seeds=session.get("seeded_applicants",[])
        assert len(seeds)==24 and len({s["application_id"] for s in seeds})==24
        assert len([s for s in seeds if s["name"].startswith("Demo ")])==20
        for seed in seeds:
            view=call("POST","/api/v1/applicant/status",{"application_id":seed["application_id"],"pin":seed["pin"]})
            detail=call("GET","/api/v1/manager/applications/"+seed["application_id"])
            assert view["stage"]==detail["stage"] and view["name"]==seed["name"]
            assert detail["numbers"]["requested_amount_inr"]==seed["amount_inr"]
        frontend_enabled = parsed.hostname == VERCEL_DEMO_HOST or bool(client.get("/").json().get("borrower_page"))
        for path in ("/apply/","/apply/apply.js","/apply/apply.css","/manager/","/manager/manager.js","/manager/manager.css","/assets/base.css"):
            response=client.get(path);assert response.status_code==(200 if frontend_enabled else 404),path
        if frontend_enabled:
            assert "Apply for a loan" in client.get("/apply/").text and "Loan Manager" in client.get("/manager/").text
        else:
            assert client.get("/console/",follow_redirects=False).status_code==404
        portal=exercise_portal(call)
        def application(scenario):
            data={"applicant_name":"Synthetic smoke-test borrower","loan_type":"personal","age_years":35,
                "bureau_score":720 if scenario=="model_caution" else 780,"monthly_income_inr":100000,
                "requested_amount_inr":600000 if scenario=="model_caution" else 300000,
                "tenure_months":24 if scenario=="model_caution" else 36,"interest_rate_annual_pct":12,
                "existing_monthly_obligations_inr":10000,"essential_monthly_expenses_inr":80000 if scenario=="affordability" else 24000,
                "pep_flag":False,"kfs_provided":True,"ovd_provided":True,"ovd_type":"PAN","kyc_mode":"Offline",
                "gender":"Female","employment_type":"salaried","processing_fee_inr":1500,"other_charges_inr":0}
            prepared=call("POST","/demo/prepare",{"application":data,"scenario":scenario})["application"]
            key=uuid.uuid4().hex
            result=call("POST","/api/v1/evaluate",prepared,{"Idempotency-Key":key})
            assert call("POST","/api/v1/evaluate",prepared,{"Idempotency-Key":key})==result
            assert result["decision_record"]["data_mode"]=="SYNTHETIC_DEMO"
            assert result["score_semantics"]=="DEFAULT_PROBABILITY" and result["approval_probability"] is None
            if result["default_probability"] is not None:
                assert result["xai_report"]["prediction_probability"]["default"]==result["default_probability"]
            assert "SYNTHETIC SOFTWARE DEMO" in result["xai_report"]["customer_summary"]
            return result
        outcomes={scenario:application(scenario) for scenario in ("healthy","affordability","missing_evidence","model_caution")}
        assert [v["decision"] for v in outcomes.values()]==["APPROVED","REVIEW_REQUIRED","REVIEW_REQUIRED","REJECTED"]
        def review(identifier,action,extra=None):
            case=call("GET","/api/v1/review-cases/"+identifier)
            body={"request_id":uuid.uuid4().hex,"expected_version":case["version"],"action":action,
                "justification":"Synthetic smoke test reviewed current evidence and controls.",
                "reason_codes":["DEMO_EVIDENCE_REVIEWED"],"evidence_refs":["urn:synthetic-demo:smoke"]}
            body.update(extra or {})
            return call("POST","/api/v1/review-cases/"+identifier+("/reevaluate" if action=="REEVALUATE" else "/actions"),body)
        approved_id=outcomes["healthy"]["decision_record"]["application_id"]
        review(approved_id,"CLAIM");accepted=review(approved_id,"ACCEPT")
        assert accepted["response"]["decision_record"]["decision_source"]=="HUMAN"
        rejected_id=outcomes["model_caution"]["decision_record"]["application_id"]
        case=call("GET","/api/v1/review-cases/"+rejected_id)
        recourse=call("POST",f"/api/v1/review-cases/{rejected_id}/recourse",{"request_id":uuid.uuid4().hex,
            "expected_version":case["version"],"minimum_net_disbursement_inr":50000,"maximum_monthly_emi_inr":20000})
        assert recourse["options"],recourse
        shifted=call("POST","/demo/cohort/shift")
        assert shifted["report"]["status"]=="CONCERN"
        premature=client.post("/api/v1/manager/model-health/resolve",json={"note":"Still checking the synthetic drift scenario.","reference":"demo:premature-resume"})
        assert premature.status_code==409
        held=application("healthy")
        assert held["decision"]=="REVIEW_REQUIRED" and "MONITORING_ACTIVE_ALERT" in held["decision_record"]["reason_codes"]
        recovered=call("POST","/demo/cohort/recovery")
        assert recovered["report"]["status"]=="MEASURED"
        resumed=call("POST","/api/v1/manager/model-health/resolve",{
            "note":"Investigated synthetic drift and verified the complete recovery window.","reference":"demo:verified-recovery"})
        assert resumed["status"]=="RUNNING" and resumed["rechecked"]>=1
        assert not [a for a in call("GET","/api/v1/monitoring/alerts")["alerts"] if a["status"]=="OPEN"]
        held_id=held["decision_record"]["application_id"]
        case=call("GET","/api/v1/review-cases/"+held_id)
        review(held_id,"CLAIM")
        renewed=review(held_id,"REEVALUATE",{"application":case["application_data"]})
        assert renewed["response"]["decision"]=="APPROVED"
        review(held_id,"ACCEPT")
        events=call("GET","/api/v1/monitoring/events")["events"]
        assert events
        return {"synthetic_only":True,"seeded_applications_verified":len(seeds),"additional_scenarios":20,
            "scenarios":{k:v["decision"] for k,v in outcomes.items()},
            "idempotent_replays":True,"verified_recourse_options":len(recourse["options"]),"shift_alerts_and_review_routing":True,
            "evidenced_resolution_and_reevaluation":True,"premature_resume_blocked":True,
            "borrower_and_manager_pages":portal,"governance_events":len(events)}


def exercise_portal(call):
    """Borrower applies on /apply/, the loan manager asks for evidence, the borrower updates, the manager approves."""
    figures={"monthly_income_inr":110000,"existing_monthly_obligations_inr":6000,"essential_monthly_expenses_inr":25000}
    person={"age_years":33,"gender":"Female","pin_code":"411001","employment_type":"salaried","id_type":"PAN",
            "pep":False,"kfs_acknowledged":True,"requested_amount_inr":250000,"tenure_months":36}
    from demo.identity import demo_pan
    product=call("GET","/api/v1/applicant/product")
    assert product["mode"]=="SYNTHETIC_DEMO" and product["bank_available"]
    quote=call("GET","/api/v1/applicant/quote?amount=250000&tenure=36")
    assert quote["monthly_emi_inr"]>0 and quote["apr_pct"]>=quote["interest_rate_annual_pct"]
    link=call("POST","/api/v1/applicant/bank-link",{**figures,"consent":True})["link_id"]
    direct=call("POST","/api/v1/applicant/applications",{**figures,**person,"request_key":uuid.uuid4().hex,
        "full_name":"Smoke Borrower A","id_number":demo_pan(790,830,"SMKPA"),"bank_link_id":link})
    assert direct["status"]["status"]=="APPROVED",direct
    pending=call("POST","/api/v1/applicant/applications",{**figures,**person,"request_key":uuid.uuid4().hex,
        "full_name":"Smoke Borrower B","id_number":demo_pan(790,830,"SMKPB")})
    identifier,pin=pending["application_id"],pending["pin"]
    assert pending["status"]["status"]=="IN_REVIEW"
    detail=call("POST",f"/api/v1/manager/applications/{identifier}/ask",{"message":"Please connect your bank account to verify income."})
    assert detail["stage"]=="waiting"
    view=call("POST","/api/v1/applicant/status",{"application_id":identifier,"pin":pin})
    assert view["status"]=="INFO_NEEDED" and "bank" in view["message"]
    link=call("POST","/api/v1/applicant/bank-link",{**figures,"consent":True,"application_id":identifier,"pin":pin})["link_id"]
    view=call("POST",f"/api/v1/applicant/applications/{identifier}/update",{**figures,"pin":pin,"request_id":uuid.uuid4().hex,
        "requested_amount_inr":250000,"tenure_months":36,"employment_type":"salaried","bank_link_id":link})
    assert view["status"]=="IN_REVIEW"
    detail=call("POST",f"/api/v1/manager/applications/{identifier}/decision",{"decision":"APPROVED","reason":"VERIFIED_AFTER_REVIEW"})
    assert detail["stage"]=="manager_approved"
    assert call("POST","/api/v1/applicant/status",{"application_id":identifier,"pin":pin})["status"]=="APPROVED"
    counts=call("GET","/api/v1/manager/dashboard")["counts"]
    assert counts["applied"]==sum(counts[k] for k in ("in_process","auto_approved","auto_rejected","needs_review","manager_approved","manager_rejected"))
    # Revised offers must use actual product amounts/fees, expose costs, and
    # return to the reviewer after acceptance rather than silently granting credit.
    for accept in (True,False):
        tight={"monthly_income_inr":100000,"existing_monthly_obligations_inr":10000,"essential_monthly_expenses_inr":55000}
        link=call("POST","/api/v1/applicant/bank-link",{**tight,"consent":True})["link_id"]
        created=call("POST","/api/v1/applicant/applications",{**person,**tight,"request_key":uuid.uuid4().hex,
            "full_name":"Smoke Offer "+("Accept" if accept else "Decline"),"id_number":demo_pan(795,825,"SMKPC" if accept else "SMKPD"),
            "requested_amount_inr":300000,"tenure_months":36,"bank_link_id":link})
        identifier,pin=created["application_id"],created["pin"]
        assert created["status"]["status"]=="IN_REVIEW"
        options=call("POST",f"/api/v1/manager/applications/{identifier}/offer-options")
        assert options["options"],options
        for option in options["options"]:
            quote=call("GET",f"/api/v1/applicant/quote?amount={option['amount_inr']}&tenure={option['tenure_months']}")
            assert abs(option["cost"]["assumed_fees_inr"]-quote["processing_fee_inr"]-quote["other_charges_inr"])<.01
        chosen=options["options"][0]
        call("POST",f"/api/v1/manager/applications/{identifier}/offer",{"run_id":options["run_id"],"option":chosen["option"]})
        view=call("POST","/api/v1/applicant/status",{"application_id":identifier,"pin":pin})
        assert view["status"]=="OFFER" and view["offer"]["conditions"] and view["offer"]["cost"]
        answered=call("POST",f"/api/v1/applicant/applications/{identifier}/offer",{"pin":pin,"request_id":uuid.uuid4().hex,"accept":accept})
        assert answered["status"]=="IN_REVIEW"
        detail=call("GET",f"/api/v1/manager/applications/{identifier}")
        if accept:
            assert detail["can_approve"] and answered["loan"]["amount_inr"]==chosen["amount_inr"]
            decision={"decision":"APPROVED","reason":"VERIFIED_AFTER_REVIEW","note":"Changed terms and all checks reviewed."}
        else:
            assert not detail["can_approve"] and detail["offer"]["status"]=="DECLINED"
            decision={"decision":"REJECTED","reason":"LOW_AFFORDABILITY","note":"Borrower declined the affordable alternative."}
        call("POST",f"/api/v1/manager/applications/{identifier}/decision",decision)
        assert call("POST","/api/v1/applicant/status",{"application_id":identifier,"pin":pin})["status"]==decision["decision"]
    return {"auto_approved":True,"ask_update_approve":True,"repriced_offer_accept_approve":True,"offer_decline_reject":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url",default="http://127.0.0.1:8765")
    parser.add_argument("--allow-hosted-demo",action="store_true",help="Allow an identified HTTPS Render demo or the exact Loan Intelligence Vercel origin")
    args=parser.parse_args()
    print(json.dumps(exercise(args.url,allow_hosted_demo=args.allow_hosted_demo),indent=2))


if __name__=="__main__":main()
