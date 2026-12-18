"""Explain authoritative records from their recorded reasons and evidence.

This module never decides eligibility, selects a threshold, or loads another model.
"""
import logging

logger = logging.getLogger(__name__)

def _fmt_currency(v) -> str:
    """Format numeric amount into human-readable INR format."""
    try:
        val = float(v)
        if abs(val) >= 10_000_000:
            return f"₹{val/10_000_000:.2f} Cr"
        elif abs(val) >= 100_000:
            return f"₹{val/100_000:.2f} L"
        else:
            return f"₹{int(val):,}"
    except Exception:
        return str(v)


def _fmt_pct(v) -> str:
    """Format ratio or percentage."""
    try:
        val = float(v)
        return f"{val:.1f}%" if val > 1.0 else f"{val*100:.1f}%"
    except Exception:
        return str(v)


FEATURE_METADATA = {'bureau_score': {'name': 'Credit Bureau Score', 'category': 'Credit History'},
 'foir_total_obligations_pct': {'name': 'Debt-to-Income (FOIR)', 'category': 'Cash Flow'},
 'monthly_income_inr': {'name': 'Monthly Net Income', 'category': 'Cash Flow'},
 'existing_monthly_obligations_inr': {'name': 'Existing Monthly Debt', 'category': 'Cash Flow'},
 'proposed_emi_inr': {'name': 'Proposed Monthly EMI', 'category': 'Loan Terms'},
 'ltv_ratio': {'name': 'Loan-to-Value (LTV)', 'category': 'Collateral'},
 'property_value_inr': {'name': 'Collateral Property Value', 'category': 'Collateral'},
 'requested_amount_inr': {'name': 'Requested Loan Principal', 'category': 'Loan Terms'},
 'sanctioned_amount_inr': {'name': 'Sanctioned Loan Principal', 'category': 'Loan Terms'},
 'interest_rate_annual_pct': {'name': 'Annual Interest Rate', 'category': 'Loan Terms'},
 'tenure_months': {'name': 'Repayment Tenure', 'category': 'Loan Terms'},
 'apr_pct': {'name': 'Annual Percentage Rate (APR)', 'category': 'Pricing & Costs'},
 'processing_fee_inr': {'name': 'Processing Fee', 'category': 'Pricing & Costs'},
 'other_charges_inr': {'name': 'Other Incidental Charges', 'category': 'Pricing & Costs'},
 'age_years': {'name': 'Applicant Age', 'category': 'Demographics'},
 'pep_flag': {'name': 'Politically Exposed Person (PEP)', 'category': 'Compliance'},
 'kfs_provided': {'name': 'Key Fact Statement (KFS)', 'category': 'Compliance'},
 'ovd_provided': {'name': 'Official Valid KYC Document', 'category': 'Compliance'},
 'pin_code': {'name': 'Geographic PIN Code', 'category': 'Demographics'},
 'interest_type_encoded': {'name': 'Interest Rate Structure', 'category': 'Loan Terms'},
 'time_to_sanction_days': {'name': 'Processing TAT', 'category': 'Operations'},
 'application_month': {'name': 'Application Month', 'category': 'Operations'},
 'gender_Female': {'name': 'Demographic (Female)', 'category': 'Demographics'},
 'gender_Male': {'name': 'Demographic (Male)', 'category': 'Demographics'},
 'gender_Other': {'name': 'Demographic (Other)', 'category': 'Demographics'}}


def explain_decision(record, features_array=None, model=None) -> dict:
    """Explain the recorded decision from its own reasons and evidence.

    ``features_array`` and ``model`` are accepted for caller compatibility only. Raw
    TreeSHAP on an uncalibrated base estimator is not an attribution of the fitted
    preprocessing + calibration composition, and the legacy approval classifier it
    once explained has been removed, so no model attribution is produced.
    """
    from agents.decision_engine import render_explanations
    result = render_explanations(record)
    raw = result["raw_data"]
    raw["model_version"] = record.model_version
    if record.score_semantics == "DEFAULT_PROBABILITY":
        raw["attribution_error"] = "Calibrated pipeline attribution is unavailable; explanations use the recorded PD, policy evidence and affordability checks."
    elif record.decision != "REVIEW_REQUIRED":
        raw["attribution_error"] = "Model attribution unavailable; decision reasons are recorded above."
    return result


def explain_prediction(features_array, applicant_data, compliance_data, risk_data,
                       model_name=None, threshold=None, *, decision_record=None, model=None) -> dict:
    """Compatibility wrapper. An authoritative record is now mandatory.

    This function deliberately does not predict eligibility or choose a threshold.
    """
    if decision_record is None:
        raise ValueError("An authoritative decision_record is required")
    return explain_decision(decision_record, features_array, model)


# -------------------------------------------------------------------------
def explain_short_circuit_rejection(applicant_data, violations, rules_applied,
                                    preprocessed=None) -> dict:
    """Legacy entry point: unresolved policy checks require review, without ML."""
    from agents.decision_engine import DecisionCheck, finalize_decision, render_explanations
    reasons = "; ".join(v.get("message", "Policy check failed") for v in violations)
    record = finalize_decision(str(applicant_data.get("application_id", "UNKNOWN")), [
        DecisionCheck(name="hard_policy", status="FAILED", code="POLICY_REVIEW_REQUIRED",
                      message=reasons or "Policy checks require manual review.")
    ])
    return render_explanations(record)
