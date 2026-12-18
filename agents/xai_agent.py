"""Explain authoritative records; optional SHAP attributes the exact scored model.

This module never decides eligibility, selects a threshold, or loads another model.
"""
import logging
import numpy as np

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
    """Explain the recorded decision; optional SHAP explains its exact model only."""
    from agents.decision_engine import render_explanations
    result = render_explanations(record)
    raw = result["raw_data"]
    raw["model_version"] = record.model_version
    if record.score_semantics == "DEFAULT_PROBABILITY":
        # TreeSHAP on an uncalibrated base estimator is not an attribution of the
        # fitted preprocessing + calibration composition. Never relabel it as one.
        raw["attribution_error"] = "Calibrated pipeline attribution is unavailable; explanations use the recorded PD, policy evidence and affordability checks."
        return result
    if record.decision == "REVIEW_REQUIRED" or features_array is None or model is None:
        return result
    try:
        import shap
        from utils.preprocessing import SimplifiedPipeline
        # Never load a separately fitted explainer: it may belong to another model.
        explainer = shap.TreeExplainer(model)
        values = np.asarray(explainer.shap_values(features_array), dtype=float)
        if values.shape != features_array.shape or not np.isfinite(values).all():
            raise ValueError("Invalid attribution shape or values")
        base = float(np.asarray(explainer.expected_value).reshape(-1)[0])
        margin = base + float(values[0].sum())
        probability = 1 / (1 + np.exp(-np.clip(margin, -700, 700)))
        if not np.isclose(probability, record.approval_probability, atol=1e-5):
            raise ValueError("Attributions do not reconstruct the recorded model score")
        names = SimplifiedPipeline().feature_order
        top = []
        for i in np.argsort(np.abs(values[0]))[::-1][:10]:
            key, value = names[i], float(values[0, i])
            metadata = FEATURE_METADATA.get(key, {})
            top.append({
                "feature": key, "feature_name": metadata.get("name", key),
                "feature_value": str(features_array[0, i]), "shap_value": value,
                "direction": "positive" if value > 0 else "negative",
                "interpretation": "Contribution to the recorded model's approval log-odds.",
            })
        raw.update(shap_available=True, shap_top_features=top,
                   attribution_scale="log_odds", base_value=base)
    except Exception:
        logger.warning("Optional attribution unavailable for %s", record.decision_id, exc_info=True)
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
