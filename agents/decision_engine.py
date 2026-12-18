"""Authoritative decision contract and deterministic eligibility policy.

All required checks must pass before the model threshold can decide eligibility.
Missing evidence, failed policies and unavailable checks require human review.
"""

import hashlib
import json
import math
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator
from rules.policy_evidence import EvidenceResult
from agents.cashflow import Assessment
from monitoring.contracts import MonitorAssessment
from serving.contracts import ModelReference, DefaultOutcome

ROOT = Path(__file__).resolve().parents[1]
ENGINE_VERSION = "6.0.0"
REQUIRED_CHECKS = frozenset({
    "input_evidence", "hard_policy", "policy_retrieval", "soft_compliance",
    "risk_assessment", "preprocessing", "model_prediction",
    "cashflow_verification", "cashflow_affordability",
    "model_monitoring",
    "model_deployment",
})


class DecisionCheck(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    status: Literal["PASS", "MISSING", "FAILED", "ERROR"]
    code: str
    message: str


class FinancialMetrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    proposed_emi_inr: float = Field(ge=0)
    foir_total_obligations_pct: float = Field(ge=0)
    ltv_ratio: Optional[float] = Field(default=None, ge=0)


class DecisionRecord(BaseModel):
    """Frozen source for API fields, notices and persisted decision records."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    application_id: str
    decision_id: str = Field(default_factory=lambda: f"DEC-{uuid.uuid4().hex}")
    decision: Literal["APPROVED", "REJECTED", "REVIEW_REQUIRED"]
    reason_codes: tuple[str, ...] = Field(min_length=1)
    reasons: tuple[str, ...] = Field(min_length=1)
    checks: tuple[DecisionCheck, ...]
    approval_probability: Optional[float] = Field(default=None, ge=0, le=1)
    score_semantics: Literal["DEFAULT_PROBABILITY", "APPROVAL_PROBABILITY"] = "DEFAULT_PROBABILITY"
    default_probability: Optional[float] = Field(default=None, ge=0, le=1)
    pd_threshold: Optional[float] = Field(default=None, ge=0, le=1)
    model_reference: Optional[ModelReference] = None
    outcome_definition: Optional[DefaultOutcome] = None
    pd_policy_evidence: Optional[EvidenceResult] = None
    threshold: Optional[float] = Field(default=None, gt=0, lt=1)
    model_name: str = "none"
    model_version: str = "unavailable"
    preprocessing_version: str = "unavailable"
    policy_version: str = "unavailable"
    policy_evidence: Optional[EvidenceResult] = None
    cashflow_assessment: Optional[Assessment] = None
    monitoring_assessment: Optional[MonitorAssessment] = None
    decision_source: Literal["AUTOMATED", "HUMAN"] = "AUTOMATED"
    purpose: Literal["LIVE_EVALUATION", "RECOURSE_SCENARIO"] = "LIVE_EVALUATION"
    data_mode: Literal["LIVE", "SYNTHETIC_DEMO"] = "LIVE"
    human_review: Optional["HumanReview"] = None
    engine_version: str = ENGINE_VERSION
    financial_metrics: Optional[FinancialMetrics] = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="before")
    @classmethod
    def read_serialized_record(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            if value.get("engine_version") in {"3.0.0","4.0.0","5.0.0"} and "score_semantics" not in value:
                value["score_semantics"] = "APPROVAL_PROBABILITY"
            if "non_default_probability" in value:
                supplied = value.pop("non_default_probability")
                expected = None if value.get("default_probability") is None else 1-value["default_probability"]
                if supplied != expected:raise ValueError("Serialized non-default probability disagrees with PD")
        if isinstance(value, dict) and "loan_eligible" in value:
            value = dict(value)
            eligible = value.pop("loan_eligible")
            if eligible is not (value.get("decision") == "APPROVED"):
                raise ValueError("Serialized eligibility disagrees with decision")
        return value

    @computed_field
    @property
    def loan_eligible(self) -> bool:
        return self.decision == "APPROVED"

    @computed_field
    @property
    def non_default_probability(self) -> Optional[float]:
        return None if self.default_probability is None else 1-self.default_probability

    @property
    def model_probability(self):
        return self.default_probability if self.score_semantics=="DEFAULT_PROBABILITY" else self.approval_probability

    @property
    def decision_threshold(self):
        return self.pd_threshold if self.score_semantics=="DEFAULT_PROBABILITY" else self.threshold

    @model_validator(mode="after")
    def validate_outcome(self):
        names = [check.name for check in self.checks]
        required = REQUIRED_CHECKS
        legacy=self.engine_version in {"3.0.0","4.0.0","5.0.0"}
        if legacy:required = required - {"model_deployment"}
        if self.engine_version in {"3.0.0", "4.0.0"}: required = required - {"model_monitoring"}
        if self.engine_version == "3.0.0": required = required - {"cashflow_verification", "cashflow_affordability"}
        if len(set(names)) != len(names):
            raise ValueError("A required check must have a single outcome")
        completed = (self.decision_source == "AUTOMATED" and self.decision != "REVIEW_REQUIRED"
                     or self.decision_source == "HUMAN" and self.decision == "APPROVED")
        if not legacy:
            if self.score_semantics!="DEFAULT_PROBABILITY" or self.approval_probability is not None or self.threshold is not None:
                raise ValueError("New decisions use PD semantics; approval probabilities and legacy thresholds are unavailable")
            if self.default_probability is not None or completed:
                ref=self.model_reference
                if (ref is None or self.pd_threshold is None or self.outcome_definition is None or self.pd_policy_evidence is None
                    or ref.model_version!=self.model_version or ref.preprocessing_version!=self.preprocessing_version
                    or ref.model_name!=self.model_name or ref.pd_threshold!=self.pd_threshold
                    or ref.outcome_definition!=self.outcome_definition or ref.data_mode!=self.data_mode):
                    raise ValueError("PD decisions require consistent release, threshold, calibration and outcome provenance")
        if self.engine_version not in {"3.0.0", "4.0.0"} and completed:
            monitoring = self.monitoring_assessment
            if monitoring is None or monitoring.status != "PASS" or monitoring.policy_evidence is None:
                raise ValueError("Completed decisions require current reviewed monitoring controls")
            if not legacy and monitoring.score_semantics!=self.score_semantics:
                raise ValueError("Monitoring score semantics differ from the lending model")
        if self.engine_version != "3.0.0" and (self.decision_source == "AUTOMATED" and self.decision != "REVIEW_REQUIRED"
                                               or self.decision_source == "HUMAN" and self.decision == "APPROVED"):
            cash = self.cashflow_assessment
            if (cash is None or cash.status != "PASS" or cash.policy_evidence is None
                    or not all((cash.consent_id, cash.consent_version, cash.evidence_id, cash.evidence_sha256))
                    or {s.scenario for s in cash.stress_tests} != {"BASE", "INCOME_SHOCK", "RATE_SHOCK", "COMBINED"}
                    or any(not s.passes for s in cash.stress_tests)):
                raise ValueError("Completed decisions require verified cash-flow evidence and passing stress tests")
        if self.decision_source == "HUMAN":
            if self.human_review is None or self.decision == "REVIEW_REQUIRED":
                raise ValueError("Human decisions require a completed review provenance")
            if self.decision == "APPROVED" and (any(c.status != "PASS" for c in self.checks) or not REQUIRED_CHECKS.issubset(c.name for c in self.checks)):
                raise ValueError("Human approval requires resolved checks")
            return self
        if self.human_review is not None:
            raise ValueError("Automated decisions cannot carry human review provenance")
        unresolved = any(check.status != "PASS" for check in self.checks)
        if self.decision == "REVIEW_REQUIRED":
            if not unresolved:
                raise ValueError("Manual review requires an unresolved check")
        else:
            if unresolved or not required.issubset(names):
                raise ValueError("Automatic decisions require every required check to pass")
            if self.model_probability is None or self.decision_threshold is None:
                raise ValueError("Automatic decisions require a model probability and threshold")
            if self.model_name == "none" or "unavailable" in (
                self.model_version, self.preprocessing_version, self.policy_version
            ):
                raise ValueError("Automatic decisions require artifact and policy versions")
            passes = self.default_probability <= self.pd_threshold if self.score_semantics=="DEFAULT_PROBABILITY" else self.approval_probability>=self.threshold
            expected = "APPROVED" if passes else "REJECTED"
            if self.decision != expected:
                raise ValueError("Decision disagrees with the recorded probability and threshold")
        return self


class HumanReview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    actor: str
    tenant_id: str
    action: Literal["ACCEPT", "OVERRIDE"]
    justification: str = Field(min_length=10)
    parent_decision_id: str
    evidence_refs: tuple[str, ...]


DecisionRecord.model_rebuild()


def serialize_record(record: DecisionRecord) -> dict:
    return record.model_dump(mode="json")


def parse_record(data: dict) -> DecisionRecord:
    return DecisionRecord.model_validate(data)


def score_probabilities(record):
    if record.model_probability is None:return {}
    if record.score_semantics=="DEFAULT_PROBABILITY":
        return {"default":record.default_probability,"non_default":record.non_default_probability}
    return {"approved":record.approval_probability,"rejected":1-record.approval_probability}


def artifact_version(blob: bytes) -> str:
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def finalize_decision(application_id: str, checks: list[DecisionCheck], **details) -> DecisionRecord:
    legacy=details.get("engine_version") in {"3.0.0","4.0.0","5.0.0"}
    semantics=details.setdefault("score_semantics","APPROVAL_PROBABILITY" if legacy else "DEFAULT_PROBABILITY")
    if isinstance(details.get("cashflow_assessment"), dict):
        details["cashflow_assessment"] = Assessment.model_validate(details["cashflow_assessment"])
    if isinstance(details.get("monitoring_assessment"), dict):
        details["monitoring_assessment"] = MonitorAssessment.model_validate(details["monitoring_assessment"])
    unresolved = [check for check in checks if check.status != "PASS"]
    if unresolved:
        decision = "REVIEW_REQUIRED"
        codes = tuple(check.code for check in unresolved)
        reasons = tuple(check.message for check in unresolved)
        cash = details.get("cashflow_assessment")
        if cash and cash.status == "REVIEW_REQUIRED":
            extra = [(code, reason) for code, reason in zip(cash.reason_codes, cash.reasons) if code not in codes]
            codes += tuple(code for code, _ in extra)
            reasons += tuple(reason for _, reason in extra)
        monitoring = details.get("monitoring_assessment")
        if monitoring and monitoring.status == "REVIEW_REQUIRED":
            for finding in monitoring.findings:
                if finding.code not in codes:
                    codes += (finding.code,)
                    reasons += (finding.message,)
    else:
        if semantics=="DEFAULT_PROBABILITY":
            probability,limit=details["default_probability"],details["pd_threshold"]
            decision="APPROVED" if probability<=limit else "REJECTED"
            codes=("PD_LIMIT_MET" if decision=="APPROVED" else "PD_LIMIT_EXCEEDED",)
            reasons=(f"All required checks passed. Calibrated probability of default {probability:.4f} "
                     f"{'is at or below' if decision=='APPROVED' else 'exceeds'} the maximum PD {limit:.4f}.",)
        else:
            probability, threshold = details["approval_probability"], details["threshold"]
            decision = "APPROVED" if probability >= threshold else "REJECTED"
            codes = ("MODEL_THRESHOLD_MET" if decision == "APPROVED" else "MODEL_THRESHOLD_NOT_MET",)
            reasons = (f"All required checks passed. Model approval probability {probability:.4f} "
                       f"{'meets' if decision == 'APPROVED' else 'is below'} threshold {threshold:.4f}.",)
    return DecisionRecord(application_id=application_id, decision=decision,
                          reason_codes=codes, reasons=reasons, checks=tuple(checks), **details)


def render_explanations(record: DecisionRecord) -> dict:
    """Render verified record fields only; no inference or generated eligibility."""
    reasons = "\n".join(f"- {reason}" for reason in record.reasons)
    notice = f"APPLICATION STATUS: {record.decision}\n\n{reasons}"
    if record.data_mode == "SYNTHETIC_DEMO":
        notice = "SYNTHETIC SOFTWARE DEMO — NOT A REAL LENDING DECISION\n" + notice
    if record.purpose == "RECOURSE_SCENARIO":
        notice = "HYPOTHETICAL RECOURSE SCENARIO — NOT A LIVE LOAN DECISION\n" + notice
    if record.decision == "REVIEW_REQUIRED":
        notice += "\n\nA loan officer must review the unresolved checks. No automatic lending decision has been made."
    metrics = record.financial_metrics
    if metrics:
        notice += (f"\n\nCalculated EMI: INR {metrics.proposed_emi_inr:.2f}; "
                   f"FOIR: {metrics.foir_total_obligations_pct:.2f}%.")
    cash = record.cashflow_assessment
    if cash and cash.monthly_income_inr is not None:
        notice += (f"\nCash-flow assessment: {cash.status}. Verified monthly income: INR {cash.monthly_income_inr:.2f}; "
                   f"monthly obligations: INR {cash.monthly_obligations_inr:.2f}; living expenses: INR {cash.living_expenses_inr:.2f}.")
        for scenario in cash.stress_tests:
            notice += (f"\n{scenario.scenario}: disposable income after EMI INR {scenario.disposable_after_emi_inr:.2f}; "
                       f"FOIR {scenario.foir_pct:.2f}%; {'PASS' if scenario.passes else 'REVIEW REQUIRED'}.")
    memo = (f"DECISION RECORD: {record.decision_id}\nAPPLICATION: {record.application_id}\n"
            f"DECISION: {record.decision}\nREASON CODES: {', '.join(record.reason_codes)}\n{reasons}\n"
            f"ENGINE: {record.engine_version}\nPOLICY: {record.policy_version}\n"
            f"MODEL: {record.model_name} ({record.model_version})\n"
            f"PREPROCESSOR: {record.preprocessing_version}\n"
            f"SCORE SEMANTICS: {record.score_semantics}\nMODEL PROBABILITY: {record.model_probability}\nTHRESHOLD: {record.decision_threshold}\n"
            "CHECKS:\n" + "\n".join(f"- {c.name}: {c.status} — {c.message}" for c in record.checks))
    if record.human_review:
        memo += (f"\nHUMAN {record.human_review.action}: {record.human_review.actor}\n"
                 f"PRIOR DECISION: {record.human_review.parent_decision_id}\n"
                 f"JUSTIFICATION: {record.human_review.justification}")
    memo += "\nPURPOSE: " + record.purpose
    memo += "\nDATA MODE: " + record.data_mode
    if record.model_reference:
        ref=record.model_reference
        target=ref.outcome_definition
        notice += (f"\n\nDefault-risk target: {target.dpd_threshold}+ days past due within {target.horizon_months} months. "
                   "Non-default probability is not an approval probability or a guarantee of repayment.")
        memo += (f"\nPD RELEASE: {ref.release_id} ({ref.release_sha256}); run {ref.run_id}; deployment {ref.deployment_id} "
                 f"generation {ref.generation}; calibration {ref.calibration_method} on {ref.calibration_rows} rows; valid until {ref.valid_until.isoformat()}")
    if record.pd_policy_evidence:
        for citation in record.pd_policy_evidence.citations:
            memo += f"\nPD POLICY [{citation.evidence_id}] {citation.source_uri} — {citation.locator}: {citation.quote}"
    monitoring = record.monitoring_assessment
    if monitoring:
        notice += f"\n\nModel monitoring: {monitoring.status}; cohort coverage: {monitoring.coverage}."
        if monitoring.coverage == "WARMING_UP":
            notice += " Population evidence is still accumulating; this does not establish subgroup fairness."
        memo += (f"\nMONITORING: {monitoring.status}; baseline {monitoring.baseline_id} ({monitoring.baseline_sha256}); "
                 f"control {monitoring.deployment_id} generation {monitoring.generation}; report {monitoring.report_id}; "
                 f"alerts {', '.join(monitoring.active_alert_ids)}; checked {monitoring.checked_at.isoformat()}")
        if monitoring.policy_evidence:
            memo += "\nMONITORING POLICY SNAPSHOT: " + monitoring.policy_evidence.snapshot_sha256
        for finding in monitoring.findings: memo += f"\n{finding.code}: {finding.metric}: {finding.message}"
    if cash:
        memo += (f"\nCASH-FLOW: {cash.status}; consent {cash.consent_id} version {cash.consent_version}; "
                 f"evidence {cash.evidence_id} ({cash.evidence_sha256}); assessed {cash.assessed_at.isoformat()}\n"
                 + "; ".join(cash.reasons))
        if cash.policy_evidence:
            for citation in cash.policy_evidence.citations:
                notice += f"\nCash-flow policy [{citation.evidence_id}]: {citation.title}, {citation.locator}."
                memo += f"\nCASH-FLOW POLICY [{citation.evidence_id}] {citation.source_uri} — {citation.locator}: {citation.quote}"
    if record.policy_evidence:
        notice += "\n\nPolicy references: " + "; ".join(
            f"[{c.evidence_id}] {c.source_type}: {c.title}, {c.locator}" for c in record.policy_evidence.citations)
        memo += "\nPOLICY EVIDENCE SNAPSHOT: " + record.policy_evidence.snapshot_sha256
        for citation in record.policy_evidence.citations:
            memo += (f"\n[{citation.evidence_id}] {citation.source_type}: {citation.title} "
                     f"(version {citation.version}; effective {citation.effective_from} to {citation.effective_to or 'open'}). "
                     f"{citation.source_uri} — {citation.locator}\nQuote: {citation.quote}")
        for issue in record.policy_evidence.unresolved:
            memo += "\nUNRESOLVED: " + issue
    return {"user_explanation": notice, "regulator_explanation": memo,
            "raw_data": {"decision": record.decision, "decision_id": record.decision_id,
                         "p_approve": record.approval_probability,
                         "p_reject": None if record.approval_probability is None else 1 - record.approval_probability,
                         "default_probability":record.default_probability,"non_default_probability":record.non_default_probability,
                         "score_semantics":record.score_semantics,"pd_threshold":record.pd_threshold,
                         "threshold": record.decision_threshold, "model_used": record.model_name,
                         "decision_record": serialize_record(record),
                         "shap_available": False, "shap_top_features": [],
                         "explanation_source": "authoritative_record"}}


def project_record(record: DecisionRecord, *, risk=None, compliance=None,
                   processing_ms=0, attribution=None) -> dict:
    """Project compatibility fields from the record, never the other way around."""
    explanations = render_explanations(record)
    if attribution and attribution.get("model_version") == record.model_version and attribution.get("decision_id") == record.decision_id:
        for key in ("shap_available", "shap_top_features", "attribution_error", "attribution_scale"):
            if key in attribution:
                explanations["raw_data"][key] = attribution[key]
    risk = risk or {"risk_score_10": None, "grade": None, "components": {},
                    "drivers": [], "reasons": [], "context": {"evaluated": False}}
    compliance = dict(compliance or {"is_compliant": False, "compliance_score": 0.0,
                                    "hard_violations": [], "hard_warnings": [], "soft_violations": [],
                                    "explanation": "Compliance evaluation has not completed.",
                                    "loan_type": "unknown", "rules_applied": [], "rag_guidelines_used": []})
    compliance["evaluation_status"] = (
        "PASS" if all(any(c.name == name and c.status == "PASS" for c in record.checks)
                      for name in ("input_evidence", "hard_policy", "policy_retrieval", "soft_compliance"))
        else "REVIEW"
    )
    compliance["is_compliant"] = compliance["evaluation_status"] == "PASS"
    return {
        "application_id": record.application_id,
        "decision_record": serialize_record(record),
        "decision": record.decision, "loan_eligible": record.loan_eligible,
        "decision_reason": " ".join(record.reasons),
        # No measured confidence estimator exists. Keep the legacy field explicit.
        "confidence_score": 0.0, "approval_probability": record.approval_probability,
        "default_probability":record.default_probability,"non_default_probability":record.non_default_probability,
        "score_semantics":record.score_semantics,"pd_threshold":record.pd_threshold,
        "selected_model": record.model_name, "processing_time_ms": processing_ms,
        "risk_assessment": risk, "compliance_result": compliance,
        "explanations": {**explanations, "customer_explanation": explanations["user_explanation"],
                         "technical_explanation": explanations["regulator_explanation"]},
        "metadata": {"application_id": record.application_id, "decision_id": record.decision_id,
                     "pipeline_version": record.engine_version, "model_version": record.model_version,
                     "timestamp": record.timestamp.isoformat(),
                     "short_circuit": record.model_probability is None},
    }


def review_response(application_id: str, code: str, message: str) -> dict:
    record = finalize_decision(application_id, [DecisionCheck(
        name="pipeline", status="ERROR", code=code, message=message)])
    return project_record(record)


def normalize_evidence(application: dict, supported_products: list[str]):
    """Validate explicit evidence and derive ratios before any rule/model call.

    Evidence flags are assertions by the calling system, not external verification.
    Supplied EMI/FOIR/LTV are checked against calculations, never trusted as inputs.
    """
    normalized = dict(application)
    issues = []

    def issue(code, message, status="MISSING"):
        issues.append(DecisionCheck(name=f"input_{code.lower()}", status=status,
                                    code=code, message=message))

    loan_type = str(application.get("loan_type", "")).lower().strip()
    normalized["loan_type"] = loan_type
    if loan_type not in supported_products:
        issue("UNSUPPORTED_PRODUCT", f"Loan product '{loan_type}' requires manual review.", "FAILED")

    bounds = {"age_years": (18, 100), "bureau_score": (300, 900),
              "monthly_income_inr": (0.01, 10_000_000),
              "requested_amount_inr": (0.01, 100_000_000),
              "tenure_months": (6, 360), "interest_rate_annual_pct": (0, 50),
              "existing_monthly_obligations_inr": (0, float("inf"))}
    for key, (low, high) in bounds.items():
        value = application.get(key)
        if value is None:
            issue(f"MISSING_{key.upper()}", f"Required evidence '{key}' is missing.")
        elif isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not low <= value <= high:
            issue(f"INVALID_{key.upper()}", f"Required evidence '{key}' is invalid.", "FAILED")
        else:
            normalized[key] = float(value)
            if key in {"age_years", "bureau_score", "tenure_months"} and not float(value).is_integer():
                issue(f"NON_INTEGER_{key.upper()}", f"Required evidence '{key}' must be a whole number.", "FAILED")

    for key in ("pep_flag", "kfs_provided", "ovd_provided"):
        value = application.get(key)
        if not isinstance(value, bool):
            issue(f"MISSING_{key.upper()}", f"An explicit boolean '{key}' assertion is required.")
        elif key != "pep_flag" and not value:
            issue(f"UNVERIFIED_{key.upper()}", f"Required evidence '{key}' has not been confirmed.", "FAILED")
    for key in ("ovd_type", "kyc_mode"):
        if not isinstance(application.get(key), str) or not application[key].strip():
            issue(f"MISSING_{key.upper()}", f"Required evidence '{key}' is missing.")

    secured = loan_type in {"housing", "vehicle", "gold"}
    if secured:
        value = application.get("property_value_inr")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            issue("MISSING_COLLATERAL_VALUE", "A positive collateral valuation is required for this secured product.")

    if issues:
        return normalized, None, issues

    principal = normalized["requested_amount_inr"]
    months = normalized["tenure_months"]
    monthly_rate = normalized["interest_rate_annual_pct"] / 1200
    emi = principal / months if monthly_rate == 0 else principal * monthly_rate / -math.expm1(-months * math.log1p(monthly_rate))
    foir = (normalized["existing_monthly_obligations_inr"] + emi) / normalized["monthly_income_inr"] * 100
    ltv = principal / normalized["property_value_inr"] if secured else None
    metrics = FinancialMetrics(proposed_emi_inr=emi, foir_total_obligations_pct=foir, ltv_ratio=ltv)
    for key, calculated, tolerance in (
        ("proposed_emi_inr", emi, max(1.0, emi * 0.01)),
        ("foir_total_obligations_pct", foir, 0.1),
        ("ltv_ratio", ltv, 0.005),
    ):
        supplied = application.get(key)
        if supplied is not None:
            if isinstance(supplied, bool) or not isinstance(supplied, (int, float)) or not math.isfinite(supplied) or (calculated is not None and abs(supplied - calculated) > tolerance):
                issue(f"INCONSISTENT_{key.upper()}", f"Supplied '{key}' disagrees with the calculated value.", "FAILED")
        normalized[key] = calculated if calculated is not None else 0.0
    # Model features use the requested terms for this application, never a prior sanction.
    normalized["sanctioned_amount_inr"] = principal
    return normalized, metrics, issues
