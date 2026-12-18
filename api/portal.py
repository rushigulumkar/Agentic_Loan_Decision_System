"""Shared logic for the borrower and loan manager pages.

Plain-language labels, loan quotes, PIN handling and the status buckets that both
pages and the manager dashboard use. Nothing here decides eligibility: outcomes
always come from the authoritative decision record.
"""
import hashlib
import hmac
import json
import math
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]

CHECK_ORDER = (
    ("input_evidence", "Application details"),
    ("hard_policy", "Lending rules"),
    ("policy_retrieval", "Policy sources"),
    ("soft_compliance", "Compliance"),
    ("cashflow_verification", "Bank statements"),
    ("cashflow_affordability", "Affordability stress test"),
    ("risk_assessment", "Risk profile"),
    ("model_deployment", "Risk model"),
    ("preprocessing", "Data preparation"),
    ("model_prediction", "Default risk"),
    ("model_monitoring", "Model health"),
)
CHECK_LABELS = dict(CHECK_ORDER)

INPUT_LABELS = {
    "MISSING_BUREAU_SCORE": "Credit score unavailable",
    "MISSING_OVD_PROVIDED": "ID not verified",
    "UNVERIFIED_OVD_PROVIDED": "ID not verified",
    "MISSING_KFS_PROVIDED": "Key Fact Statement not acknowledged",
    "UNVERIFIED_KFS_PROVIDED": "Key Fact Statement not acknowledged",
    "UNSUPPORTED_PRODUCT": "Unsupported loan product",
}

REVIEW_LABELS = {
    "input_evidence": "Missing details",
    "hard_policy": "Lending rule not met",
    "policy_retrieval": "Policy source unavailable",
    "soft_compliance": "Compliance concern",
    "cashflow_verification": "Bank evidence missing",
    "cashflow_affordability": "Affordability concern",
    "risk_assessment": "Risk model unavailable",
    "model_deployment": "Risk model unavailable",
    "preprocessing": "Risk model unavailable",
    "model_prediction": "Risk model unavailable",
    "model_monitoring": "Held by model check",
}

MANAGER_REASONS = {
    "APPROVED": {
        "VERIFIED_AFTER_REVIEW": "Checked and verified",
        "ACCEPTABLE_RISK": "Risk acceptable",
        "OTHER": "Other",
    },
    "REJECTED": {
        "HIGH_DEFAULT_RISK": "High default risk",
        "LOW_AFFORDABILITY": "Can't afford the EMI",
        "INCOMPLETE_EVIDENCE": "Evidence incomplete",
        "POLICY_NOT_MET": "Lending rule not met",
        "KYC_CONCERN": "Identity concern",
        "OTHER": "Other",
    },
}
AUTO_REJECTION_LABEL = "Default risk above limit"

STAGES = ("auto_approved", "auto_rejected", "needs_review", "waiting", "manager_approved", "manager_rejected")


# ── Product and quote ──────────────────────────────────────────────────────

def load_product() -> dict:
    return json.loads((ROOT / "rules/applicant_product.json").read_text(encoding="utf-8"))


def emi(amount: float, months: int, annual_rate_pct: float) -> float:
    rate = annual_rate_pct / 1200
    if rate == 0:
        return amount / months
    return amount * rate / -math.expm1(-months * math.log1p(rate))


def apr(net_disbursed: float, payment: float, months: int) -> float:
    """Annual percentage rate from the monthly internal rate of return."""
    low, high = 0.0, 1.0
    for _ in range(200):
        mid = (low + high) / 2
        present = payment * months if mid == 0 else payment * -math.expm1(-months * math.log1p(mid)) / mid
        low, high = (mid, high) if present > net_disbursed else (low, mid)
    return round((low + high) / 2 * 1200, 2)


def quote(amount: float, months: int, product: Optional[dict] = None) -> dict:
    product = product or load_product()
    if not product["minimum_amount_inr"] <= amount <= product["maximum_amount_inr"]:
        raise ValueError(f"Amount must be between ₹{product['minimum_amount_inr']:,} and ₹{product['maximum_amount_inr']:,}")
    if months not in product["tenure_options_months"]:
        raise ValueError("Choose one of the offered tenures")
    rate = product["interest_rate_annual_pct"]
    payment = emi(amount, months, rate)
    fee = round(amount * product["processing_fee_pct"] / 100, 2)
    charges = float(product["other_charges_inr"])
    net = amount - fee - charges
    return {
        "amount_inr": amount, "tenure_months": months, "interest_rate_annual_pct": rate,
        "interest_type": product["interest_type"], "monthly_emi_inr": round(payment, 2),
        "processing_fee_inr": fee, "other_charges_inr": charges, "net_disbursed_inr": round(net, 2),
        "total_interest_inr": round(payment * months - amount, 2), "total_payable_inr": round(payment * months + fee + charges, 2),
        "apr_pct": apr(net, payment, months),
    }


# ── PIN ────────────────────────────────────────────────────────────────────

def prepare_offer_candidate(application,product=None):
    """Use the borrower product's amount steps and actual fees before verification."""
    product=product or load_product()
    amount=math.floor(application["requested_amount_inr"]/product["amount_step_inr"])*product["amount_step_inr"]
    priced=quote(amount,application["tenure_months"],product)
    return {**application,"requested_amount_inr":amount,
            "interest_rate_annual_pct":priced["interest_rate_annual_pct"],"interest_type":priced["interest_type"],
            "processing_fee_inr":priced["processing_fee_inr"],"other_charges_inr":priced["other_charges_inr"],
            "apr_pct":priced["apr_pct"]}

def new_pin() -> str:
    return f"{secrets.randbelow(10**6):06d}"


def hash_pin(pin: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()
    return f"{salt}${digest}"


def check_pin(pin: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
        digest = hashlib.pbkdf2_hmac("sha256", str(pin).encode(), bytes.fromhex(salt), 200_000).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# ── Connectors (bank, identity) ────────────────────────────────────────────

@dataclass
class Connectors:
    """Provider adapters. Real deployments plug in Account Aggregator / bureau / KYC
    integrations; until then bank linking is unavailable and identity is unverified,
    which sends applications to manual review instead of fabricating evidence."""
    link_bank: Optional[Callable[[str, str, dict], str]] = None
    verify_identity: Optional[Callable[[str, str], dict]] = None
    mode: str = "LIVE"

    @property
    def bank_available(self) -> bool:
        return self.link_bank is not None

    def identity(self, id_type: str, id_number: str) -> dict:
        if self.verify_identity is None:
            return {"bureau_score": None, "ovd_provided": None}
        return self.verify_identity(id_type, id_number)


def connectors(app) -> Connectors:
    return getattr(app.state, "applicant_connectors", None) or Connectors()


def portal_tenant() -> str:
    tenant = os.getenv("APPLICANT_TENANT_ID", "").strip()
    if not tenant:
        raise LookupError("Applications are not open")
    return tenant


# ── Stage, reasons and timeline ────────────────────────────────────────────

def record_of(case) -> dict:
    return case.current_response["decision_record"]


def stage(case, file=None) -> str:
    decision = record_of(case)["decision"]
    if case.status == "AUTO_DECIDED":
        return "auto_approved" if decision == "APPROVED" else "auto_rejected"
    if case.status == "RESOLVED":
        return "manager_approved" if decision == "APPROVED" else "manager_rejected"
    if case.status == "INFORMATION_REQUIRED":
        return "waiting"
    if file is not None and (file.offer or {}).get("status") == "PENDING":
        return "waiting"
    return "needs_review"


def failing_check(record: dict) -> Optional[dict]:
    for check in record.get("checks", []):
        if check["status"] != "PASS":
            return check
    return None


def check_group(name: str) -> str:
    return "input_evidence" if name.startswith("input_") else name


FEATURE_WORDS = {"bureau_score": "credit score", "monthly_income_inr": "income", "requested_amount_inr": "loan amount",
                 "tenure_months": "tenure", "interest_rate_annual_pct": "interest rate",
                 "existing_monthly_obligations_inr": "existing EMIs", "essential_monthly_expenses_inr": "living expenses",
                 "foir_total_obligations_pct": "FOIR"}
DRIFT_CODES = {"MONITORING_ACTIVE_ALERT", "MONITORING_CHANGED", "MONITORING_STALE"}


def monitoring_codes(record: dict) -> set:
    findings = (record.get("monitoring_assessment") or {}).get("findings") or []
    return {f["code"] for f in findings} | {c for c in record.get("reason_codes", []) if c.startswith("MONITORING_")}


def out_of_range_features(record: dict) -> list:
    findings = (record.get("monitoring_assessment") or {}).get("findings") or []
    return sorted({FEATURE_WORDS.get(f["metric"], f["metric"]) for f in findings if f["code"] == "MONITORING_OUT_OF_REFERENCE"})


def drift_held(record: dict) -> bool:
    """The model-health result carries a cohort-wide alert (open alert IDs or a drift code)."""
    assessment = record.get("monitoring_assessment") or {}
    return bool(assessment.get("active_alert_ids")) or bool(monitoring_codes(record) & DRIFT_CODES)


def is_drift_hold(record: dict) -> bool:
    """Held because of a cohort-wide model alert (cleared by resuming), not the applicant's own data."""
    check = failing_check(record)
    return bool(check and check["name"] == "model_monitoring" and drift_held(record))


def specific_reason(record: dict, check: dict) -> str:
    """One short, specific reason for the check that stopped automation."""
    group = check_group(check["name"])
    codes = set(record.get("reason_codes", [])) | set((record.get("cashflow_assessment") or {}).get("reason_codes") or [])
    message = check.get("message", "").lower()
    if group == "input_evidence":
        return INPUT_LABELS.get(check["code"], REVIEW_LABELS["input_evidence"])
    if group == "hard_policy":
        if "bureau" in message: return "Credit score below minimum"
        if "foir" in message: return "EMI burden too high (FOIR)"
        if "pep" in message: return "Politically exposed person"
        if "ltv" in message: return "Loan-to-value too high"
        return "Lending rule not met"
    if group == "cashflow_verification":
        if "CASHFLOW_EVIDENCE_UNAVAILABLE" in codes: return "Bank evidence missing"
        if "INCOME_MISMATCH" in codes: return "Income doesn't match bank"
        if "OBLIGATION_MISMATCH" in codes: return "EMIs don't match bank"
        if any("CONSENT" in c for c in codes): return "Bank consent expired or revoked"
        return "Bank evidence issue"
    if group == "cashflow_affordability":
        if any(c.endswith("_FAILED") for c in codes): return "Fails affordability stress test"
        return "Affordability concern"
    if group == "model_monitoring":
        found = monitoring_codes(record)
        if drift_held(record): return "Held by model check"
        if "MONITORING_OUT_OF_REFERENCE" in found: return "Outside model's tested range"
        return "Model health unavailable"
    return REVIEW_LABELS.get(group, "Needs a manager decision")


def review_reason(record: dict) -> str:
    check = failing_check(record)
    if check is None:
        if record["decision"] == "APPROVED":
            return "Recommended for approval"
        if record["decision"] == "REJECTED":
            return AUTO_REJECTION_LABEL
        return "Needs a manager decision"
    return specific_reason(record, check)


def rejection_reason(case) -> str:
    record = record_of(case)
    review = record.get("human_review")
    if review:
        for code in record["reason_codes"][1:]:
            label = MANAGER_REASONS["REJECTED"].get(code)
            if label:
                return label
        return "Rejected by manager"
    return AUTO_REJECTION_LABEL


def checks_view(record: dict) -> list:
    present = {}
    for check in record.get("checks", []):
        group = check_group(check["name"])
        if group not in present or check["status"] != "PASS":
            present[group] = check
    rows = []
    for name, label in CHECK_ORDER:
        check = present.get(name)
        if check is None:
            rows.append({"name": name, "label": label, "status": "NOT_REACHED", "message": "Not reached"})
        else:
            message = check["message"]
            if check["status"] != "PASS":
                if name == "hard_policy":
                    message = check["message"]
                elif name == "model_monitoring" and "MONITORING_OUT_OF_REFERENCE" in monitoring_codes(record) \
                        and not drift_held(record):
                    message = "Outside the model's tested range: " + ", ".join(out_of_range_features(record))
                else:
                    message = specific_reason(record, check)
            rows.append({"name": name, "label": label, "status": check["status"], "message": message})
    return rows


def money(case) -> dict:
    data = case.application_data
    record = record_of(case)
    metrics = record.get("financial_metrics") or {}
    return {
        "requested_amount_inr": data.get("requested_amount_inr"),
        "tenure_months": data.get("tenure_months"),
        "interest_rate_annual_pct": data.get("interest_rate_annual_pct"),
        "monthly_income_inr": data.get("monthly_income_inr"),
        "existing_monthly_obligations_inr": data.get("existing_monthly_obligations_inr"),
        "essential_monthly_expenses_inr": data.get("essential_monthly_expenses_inr"),
        "monthly_emi_inr": metrics.get("proposed_emi_inr"),
        "foir_pct": metrics.get("foir_total_obligations_pct"),
        "default_probability": record.get("default_probability"),
        "pd_limit": record.get("pd_threshold"),
    }


EVENT_LABELS = {
    "REQUEST_INFORMATION": "Asked borrower for information",
    "REEVALUATE": "Re-checked with updated details",
    "ACCEPT": "Manager decision",
    "OVERRIDE": "Manager decision",
    "RELEASE": "Case released",
    "MONITORING_HOLD": "Held: automation paused",
}


def timeline(case, events, file=None) -> list:
    original = case.original_response["decision_record"]
    items = [{"at": case.created_at.isoformat() + "Z", "label": "Application submitted"}]
    if original.get("cashflow_assessment"):
        items.append({"at": case.created_at.isoformat() + "Z", "label": "Bank statements connected"})
    items.append({"at": case.created_at.isoformat() + "Z", "label": "Platform: " + outcome_word(original["decision"])})
    for event in events:
        if event.action in ("CLAIM", "TAKE_OVER"):
            continue
        label = EVENT_LABELS.get(event.action, event.action.replace("_", " ").capitalize())
        if event.action in ("ACCEPT", "OVERRIDE"):
            label = "Manager: " + outcome_word(event.resulting_response["decision_record"]["decision"])
        elif event.action == "REEVALUATE" and "OFFER_ACCEPTED" in (event.reason_codes or []):
            label = "Borrower accepted offer, re-checked"
        elif event.action == "REEVALUATE" and "MONITORING_RESUMED" in (event.reason_codes or []):
            label = "Automation resumed, re-checked: " + outcome_word(event.resulting_response["decision_record"]["decision"])
        elif event.action == "REEVALUATE" and "BORROWER_UPDATE" in (event.reason_codes or []):
            label = "Borrower updated details, re-checked"
        items.append({"at": event.timestamp.isoformat() + "Z", "label": label})
    offer = (file.offer if file else None) or {}
    if offer.get("sent_at"):
        items.append({"at": offer["sent_at"], "label": "Offer sent to borrower"})
    if offer.get("answered_at") and offer.get("status") == "DECLINED":
        items.append({"at": offer["answered_at"], "label": "Borrower declined offer"})
    items.sort(key=lambda item: item["at"])
    return items


def outcome_word(decision: str) -> str:
    return {"APPROVED": "approved", "REJECTED": "rejected", "REVIEW_REQUIRED": "sent to review"}.get(decision, decision.lower())


def applicant_name(case, file=None) -> str:
    if file is not None:
        return file.applicant_name
    return str(case.application_data.get("applicant_name") or "Applicant " + case.application_id[-4:])


# ── Borrower status view ───────────────────────────────────────────────────

def borrower_view(case, file) -> dict:
    current = stage(case, file)
    record = record_of(case)
    data = case.application_data
    view = {"application_id": case.application_id, "name": file.applicant_name, "stage": current,
            "updated_at": case.updated_at.isoformat() + "Z",
            "loan": {"amount_inr": data.get("requested_amount_inr"), "tenure_months": data.get("tenure_months"),
                     "monthly_emi_inr": (record.get("financial_metrics") or {}).get("proposed_emi_inr"),
                     "interest_rate_annual_pct": data.get("interest_rate_annual_pct")}}
    if current in ("auto_approved", "manager_approved"):
        view.update(status="APPROVED", headline="Approved")
    elif current in ("auto_rejected", "manager_rejected"):
        view.update(status="REJECTED", headline="Not approved", reason=rejection_reason(case))
    elif case.status == "INFORMATION_REQUIRED":
        view.update(status="INFO_NEEDED", headline="More information needed", message=file.message,
                    form={k: data.get(k) for k in ("monthly_income_inr", "existing_monthly_obligations_inr",
                          "essential_monthly_expenses_inr", "requested_amount_inr", "tenure_months", "employment_type")})
    elif (file.offer or {}).get("status") == "PENDING":
        offer = file.offer
        view.update(status="OFFER", headline="New offer", offer={k: offer[k] for k in
                    ("amount_inr", "tenure_months", "monthly_emi_inr", "interest_rate_annual_pct")})
        view["offer"].update(cost=offer.get("cost"),conditions=offer.get("conditions",[]))
    else:
        view.update(status="IN_REVIEW", headline="A loan manager is reviewing")
    return view


# ── What the manager needs to know or ask for ──────────────────────────────

FIELD_WORDS = {"age_years": "age", "bureau_score": "credit report", "monthly_income_inr": "monthly income",
               "interest_rate_annual_pct": "interest rate", "existing_monthly_obligations_inr": "existing EMIs",
               "requested_amount_inr": "loan amount", "tenure_months": "tenure", "ovd_type": "ID document type",
               "kyc_mode": "KYC method", "pep_flag": "politically exposed person declaration"}
MONEY_FEATURES = {"monthly_income_inr", "requested_amount_inr", "existing_monthly_obligations_inr", "essential_monthly_expenses_inr"}


def rupees(value) -> str:
    """Indian digit grouping, e.g. ₹1,00,000."""
    if value is None:
        return "N/A"
    digits = str(abs(round(float(value))))
    head, tail = digits[:-3], digits[-3:]
    while len(head) > 2:
        tail = head[-2:] + "," + tail
        head = head[:-2]
    text = (head + "," + tail) if head else tail
    return ("-₹" if float(value) < 0 else "₹") + text


def _min_surplus() -> float:
    try:
        return float(json.loads((ROOT / "rules/cashflow_policy.json").read_text())["minimum_surplus_inr"])
    except (OSError, KeyError, ValueError):
        return 0.0


def guidance(case) -> dict:
    """Exactly what is missing or wrong, what to do, and a ready message for the borrower.

    ``needed``: short lines naming the information and figures involved.
    ``action``: what the manager can do. ``ask``: a suggested borrower message, or None
    when nothing the borrower sends would change the outcome."""
    record, data = record_of(case), case.application_data
    check = failing_check(record)
    cash = record.get("cashflow_assessment") or {}
    metrics = record.get("financial_metrics") or {}
    codes = set(record.get("reason_codes", [])) | set(cash.get("reason_codes") or [])
    if check is None:
        if record["decision"] == "APPROVED":
            return {"needed": [], "action": "All checks passed. Ready to approve.", "ask": None}
        return {"needed": [], "action": "Review the recorded outcome.", "ask": None}
    group = check_group(check["name"])

    if group == "input_evidence":
        code = check["code"]
        if code in ("MISSING_OVD_PROVIDED", "UNVERIFIED_OVD_PROVIDED"):
            return {"needed": ["Verified ID (PAN or Aadhaar KYC)"], "action": "Ask the borrower to complete KYC.",
                    "ask": "Please complete your ID verification (PAN or Aadhaar KYC) so we can continue."}
        if code in ("MISSING_KFS_PROVIDED", "UNVERIFIED_KFS_PROVIDED"):
            return {"needed": ["Key Fact Statement acceptance"], "action": "Ask the borrower to accept the Key Fact Statement.",
                    "ask": "Please review and accept the Key Fact Statement for your loan."}
        if code == "MISSING_BUREAU_SCORE":
            return {"needed": ["Credit report from the bureau"],
                    "action": "Pull the credit report from the bureau.", "ask": None}
        if code == "UNSUPPORTED_PRODUCT":
            return {"needed": [], "action": "This loan product isn't supported for automation. Decide manually.", "ask": None}
        field = code.split("_", 1)[1].lower() if "_" in code else code.lower()
        words = FIELD_WORDS.get(field, field.replace("_inr", "").replace("_", " "))
        return {"needed": [words.capitalize() + (" is missing" if code.startswith("MISSING") else " is invalid")],
                "action": "Ask the borrower to provide it.", "ask": f"Please provide your {words} so we can continue."}

    if group == "hard_policy":
        message = check["message"]
        lower = message.lower()
        if "bureau" in lower:
            return {"needed": [message], "action": "Nothing the borrower can send changes the credit score. "
                    "Approval is blocked until the lender's required checks pass. Reject with a recorded reason, or obtain a corrected bureau report through the lender.", "ask": None}
        if "foir" in lower:
            line = (f"Existing EMIs {rupees(data.get('existing_monthly_obligations_inr'))} + new EMI "
                    f"{rupees(metrics.get('proposed_emi_inr'))} on income {rupees(data.get('monthly_income_inr'))}")
            return {"needed": [message, line], "action": "Send an offer with a smaller amount or longer tenure, "
                    "or ask whether an existing loan has been closed.",
                    "ask": "Our checks show your EMIs are too high for this loan. If you have closed or will close an "
                           "existing loan, please share the closure letter and update your existing EMIs."}
        if "pep" in lower:
            return {"needed": ["Source-of-funds declaration", "Enhanced due-diligence documents"],
                    "action": "Collect enhanced due diligence before deciding.",
                    "ask": "As a politically exposed person, please share a source-of-funds declaration and "
                           "supporting documents for enhanced due diligence."}
        return {"needed": [message], "action": "Decide manually.", "ask": None}

    if group == "cashflow_verification":
        if "CASHFLOW_EVIDENCE_UNAVAILABLE" in codes:
            return {"needed": ["Last 3 months of bank statements"], "action": "Ask the borrower to connect their bank.",
                    "ask": "Please connect your bank account so we can verify your income and EMIs."}
        if "INCOME_MISMATCH" in codes:
            declared, bank = data.get("monthly_income_inr"), cash.get("monthly_income_inr")
            return {"needed": [f"Declared income {rupees(declared)} / month, bank shows {rupees(bank)}"],
                    "action": "Ask the borrower to correct their income or connect the account their salary is paid into.",
                    "ask": f"Your bank statements show a monthly income of {rupees(bank)}, but you entered {rupees(declared)}. "
                           "Please correct your income, or connect the bank account your salary is paid into."}
        if "OBLIGATION_MISMATCH" in codes:
            declared, bank = data.get("existing_monthly_obligations_inr"), cash.get("monthly_obligations_inr")
            return {"needed": [f"Declared EMIs {rupees(declared)} / month, bank shows {rupees(bank)}"],
                    "action": "Ask the borrower to update their existing EMIs.",
                    "ask": f"Your bank statements show EMI payments of {rupees(bank)} per month, but you entered "
                           f"{rupees(declared)}. Please update your existing EMIs."}
        if any("CONSENT" in c for c in codes):
            return {"needed": ["Current bank consent"], "action": "Ask the borrower to reconnect their bank.",
                    "ask": "Your bank connection has expired. Please reconnect your bank account."}
        return {"needed": ["Usable bank statements"], "action": "Ask the borrower to reconnect their bank.",
                "ask": "We couldn't use your bank statements. Please reconnect your bank account."}

    if group == "cashflow_affordability":
        floor = _min_surplus()
        failed = [t for t in cash.get("stress_tests") or [] if not t.get("passes")]
        names = {"BASE": "as things are", "INCOME_SHOCK": "after a 20% income drop", "RATE_SHOCK": "after a rate rise",
                 "COMBINED": "after an income drop and rate rise"}
        lines = [f"{rupees(t['disposable_after_emi_inr'])} left each month {names.get(t['scenario'], t['scenario'])} "
                 f"(minimum {rupees(floor)})" for t in failed]
        lines.append(f"Living expenses {rupees(cash.get('living_expenses_inr'))}, existing EMIs "
                     f"{rupees(cash.get('monthly_obligations_inr'))}, income {rupees(cash.get('monthly_income_inr'))}")
        return {"needed": lines, "action": "Send an offer with a smaller EMI, or ask the borrower to confirm their expenses.",
                "ask": f"Please confirm your monthly living expenses ({rupees(cash.get('living_expenses_inr'))}). "
                       "If they are lower, update them so we can re-check affordability."}

    if group == "model_monitoring":
        if drift_held(record):
            return {"needed": [], "action": "Automation is paused for all applicants. Resume or re-check from the "
                    "Model health banner.", "ask": None}
        findings = (record.get("monitoring_assessment") or {}).get("findings") or []
        lines = []
        for f in findings:
            if f["code"] == "MONITORING_OUT_OF_REFERENCE":
                value = rupees(f.get("value")) if f["metric"] in MONEY_FEATURES else f.get("value")
                lines.append(f"{FEATURE_WORDS.get(f['metric'], f['metric']).capitalize()} {value} is outside the range the model was tested on")
        return {"needed": lines, "action": "The model's score isn't reliable for this applicant. Decide manually.", "ask": None}

    return {"needed": [check["message"]], "action": "Decide manually.", "ask": None}


def approval_block(detail: str, case) -> str:
    """Turn an approval refusal into what exactly is out of date or missing."""
    text = detail.lower()
    if failing_check(record_of(case)) is not None or "mandatory checks" in text or "resolve required checks" in text:
        # A failing check is the real blocker, whichever backend guard reported first.
        return "Can't approve: " + review_reason(record_of(case)) + ". " + guidance(case)["action"]
    if "stale evidence" in text:
        when = record_of(case).get("timestamp", "")[:10]
        return (f"Can't approve: this assessment is from {when} and approvals need today's evidence. "
                "Ask the borrower to reconnect their bank to refresh it.")
    if "cash-flow" in text or "monitoring" in text or "model" in text:
        return ("Can't approve: the bank consent or model checks changed after this was assessed. "
                "Ask the borrower to reconnect their bank, or re-check from the Model health banner.")
    if "policy" in text:
        return "Can't approve: the lending policy changed after this was assessed. The application needs a re-check."
    return detail
