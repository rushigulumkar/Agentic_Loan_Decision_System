"""Only the demo's soft-policy fixture lives here; scoring uses the fitted calibrated PD bundle."""
def soft_compliance(application,guidelines,*,hard_result):
    return {"evaluation_status":"complete","is_compliant":hard_result.is_compliant,"compliance_score":1.0,
        "hard_violations":[],"hard_warnings":[],"soft_violations":[],"loan_type":application["loan_type"],
        "rules_applied":hard_result.rules_applied,"rag_guidelines_used":[],
        "explanation":"Deterministic synthetic demonstration adapter; no regulatory or lender compliance certification."}
