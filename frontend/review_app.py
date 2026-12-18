"""Run: streamlit run frontend/review_app.py"""
import os
import uuid
import requests
import streamlit as st

st.set_page_config(page_title="Loan Intelligence · Review queue", layout="wide")
st.title("Loan Intelligence · Review queue")
api=st.sidebar.text_input("API URL",os.getenv("API_BASE_URL","http://localhost:8000")).rstrip("/")
token=st.sidebar.text_input("Review credential",type="password")
status=st.sidebar.selectbox("Queue",["OPEN","IN_REVIEW","INFORMATION_REQUIRED","AUTO_DECIDED","RESOLVED"])


def call(method,path,**kwargs):
    response=requests.request(method,api+"/api/v1"+path,headers={"Authorization":"Bearer "+token},timeout=(5,120),**kwargs)
    if not response.ok:
        st.error(f"Request failed ({response.status_code}): {response.json().get('detail','Please retry')}")
        st.stop()
    return response.json()


if not token: st.info("Enter your reviewer, supervisor or auditor credential.");st.stop()
queue=call("GET","/review-cases",params={"status":status,"limit":100})
st.caption(f"{queue['total']} cases in this queue")
if not queue["cases"]:st.stop()
selected=st.selectbox("Application",[case["application_id"] for case in queue["cases"]])
case=call("GET","/review-cases/"+selected)
st.write({"status":case["status"],"version":case["version"],"assignee":case["assignee"],"decision":case["decision"]})
record=case["response"]["decision_record"]
st.subheader("Decision reasons and evidence")
st.write(record["reason_codes"])
for reason in record["reasons"]:st.write(reason)
with st.expander("Policy citations and checks",expanded=True):
    st.json({"checks":record["checks"],"policy_evidence":record.get("policy_evidence")})
with st.expander("Application evidence"):st.json(case["application_data"])
with st.expander("Fairness and model monitoring",expanded=True):
    monitoring=record.get("monitoring_assessment")
    if monitoring:st.json(monitoring)
    else:st.info("No monitoring assessment on this historical record; re-evaluate under current controls before approval.")
with st.expander("Consented cash-flow assessment",expanded=True):
    cash=record.get("cashflow_assessment")
    if cash:
        st.json(cash)
        if cash.get("consent_id"):
            st.write("Current consent",call("GET","/cashflow/consents/"+cash["consent_id"]))
        st.caption("Consent status is checked again before approval. Historical assessments retain their original evidence version.")
    else:
        st.info("No completed cash-flow assessment. Request current consented statement evidence and re-evaluate.")
    st.caption("For re-evaluation supply borrower_subject_id, cashflow_evidence_id and essential_monthly_expenses_inr in the corrected application. Evidence is imported through the authenticated cash-flow API.")
with st.expander("Review history"):st.json(case["events"])
with st.expander("Borrower recourse: verified conditional scenarios"):
    st.caption("Scenarios preserve the current decision. Revised pricing/KFS, debt closure proof and a fresh live assessment remain required.")
    with st.form("recourse-search"):
        minimum_net=st.number_input("Minimum useful net loan proceeds (INR)",min_value=1.0,value=50000.0)
        maximum_emi=st.number_input("Maximum monthly EMI (INR; zero uses lender cap)",min_value=0.0,value=0.0)
        available_cash=st.number_input("Independent cash available for debt settlement (INR)",min_value=0.0,value=0.0)
        reserve_cash=st.number_input("Cash reserve to retain (INR)",min_value=0.0,value=0.0)
        cash_ref=st.text_input("Cash evidence reference (required for debt scenarios)")
        payoff_json=st.text_area("Verified debt payoff quotes JSON array",value="[]")
        search=st.form_submit_button("Calculate and verify options")
    if search:
        import json
        try:payoffs=json.loads(payoff_json)
        except ValueError:st.error("Enter a JSON array of payoff quotes");st.stop()
        proposal={"expected_version":case["version"],"minimum_net_disbursement_inr":minimum_net,
            "maximum_monthly_emi_inr":maximum_emi or None,"available_cash_inr":available_cash,
            "minimum_cash_reserve_inr":reserve_cash,"cash_evidence_ref":cash_ref or None,"debt_payoffs":payoffs}
        identity=json.dumps([selected,proposal],sort_keys=True)
        if st.session_state.get("recourse_identity")!=identity:
            st.session_state.recourse_identity=identity
            st.session_state.recourse_request_id=uuid.uuid4().hex
        proposal["request_id"]=st.session_state.recourse_request_id
        report=call("POST","/review-cases/"+selected+"/recourse",json=proposal)
        st.session_state.recourse_report=report
        st.session_state.pop("recourse_identity",None)
    report=st.session_state.get("recourse_report")
    if report and report.get("application_id")==selected:
        st.write({"status":report["status"],"verified_options":len(report["options"]),"evaluated":report["evaluated"],"base_version":report["base_version"]})
        if report["base_version"]!=case["version"]:st.warning("This report belongs to an earlier case version. Calculate a new report before proceeding.")
        for option in report["options"]:
            st.write({"option":option["option_id"],"strategy":option["strategy"],"changes":option["changes"],"cost":option["cost"]})
            st.write(option["cost_explanation"])
            st.write(option["remaining_conditions"])
            with st.expander("Exact hypothetical application and verification"):
                st.json({"application":option["scenario_application"],"verification":option["verification_response"]})
        st.write(report["conditions"])

with st.form("review-action"):
    action=st.selectbox("Action",["CLAIM","TAKE_OVER","REQUEST_INFORMATION","ACCEPT","OVERRIDE","RELEASE","REEVALUATE"])
    outcome=st.selectbox("Override outcome",["REJECTED","APPROVED"])
    justification=st.text_area("Justification (required)")
    reason_codes=st.text_input("Reason codes, comma separated")
    evidence_refs=st.text_input("Evidence reference IDs, comma separated")
    updated=st.text_area("Corrected application JSON (for re-evaluation)")
    submit=st.form_submit_button("Record action")
if submit:
    import json
    body={"expected_version":case["version"],"action":action,"justification":justification,
        "reason_codes":[x.strip() for x in reason_codes.split(",") if x.strip()],
        "evidence_refs":[x.strip() for x in evidence_refs.split(",") if x.strip()]}
    endpoint="/review-cases/"+selected+("/reevaluate" if action=="REEVALUATE" else "/actions")
    if action=="OVERRIDE":body["decision"]=outcome
    if action=="REEVALUATE":
        try:body["application"]=json.loads(updated)
        except ValueError:st.error("Enter valid corrected application JSON");st.stop()
    identity=json.dumps([selected,body],sort_keys=True)
    if st.session_state.get("pending_identity")!=identity:
        st.session_state.pending_identity=identity
        st.session_state.pending_request_id=uuid.uuid4().hex
    body["request_id"]=st.session_state.pending_request_id
    call("POST",endpoint,json=body)
    st.session_state.pop("pending_identity",None)
    st.success("Action recorded")
    st.rerun()
