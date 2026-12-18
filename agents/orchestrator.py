"""Loan evaluation with one deterministic decision and review on unresolved checks."""

import json
import logging
import math
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.decision_engine import (
    ROOT, DecisionCheck, artifact_version, finalize_decision,
    normalize_evidence, project_record,
)
from agents.compliance_agent import check_rbi_compliance
from agents.rag_agent import retrieve_feature_guidelines
from agents.risk_agent import compute_risk_score
from rules.rule_engine import evaluate_hard_constraints, load_rules
from rules.policy_evidence import EvidenceResult, validate_result
from agents.cashflow import assess_cashflow, stress_test
from monitoring.service import assess_monitoring
from serving.service import load_serving_model
from api.routes.models import validate_pd_policy

logger = logging.getLogger(__name__)


class DecisionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    version: str
    supported_products: list[Literal["housing", "personal", "vehicle", "gold"]] = Field(min_length=1)
    score_semantics: Literal["DEFAULT_PROBABILITY"]
    threshold_basis: str


def preprocess_application(application, serving_model):
    return serving_model.prepare(application), serving_model.reference.preprocessing_version


def predict_application(features, serving_model):
    return serving_model.predict(features), serving_model.bundle, serving_model.reference.model_version


def validate_pd_policy_from_reference(serving_model, expected):
    from serving.service import read_release
    ref=serving_model.reference
    release, checksum, _=read_release(ref.release_id,expected_checksum=ref.release_sha256,data_mode=ref.data_mode)
    return validate_pd_policy(release,checksum,expected)


class LoanDecisionOrchestrator:
    def __init__(self, *, soft_compliance=None, preprocessor=None, predictor=None, model_name=None, data_mode="LIVE"):
        # Server-owned adapters support isolated synthetic demos without changing
        # production globals or accepting client-selected scoring implementations.
        self.soft_compliance = soft_compliance
        self.preprocessor = preprocessor
        self.predictor = predictor
        self.model_name = model_name
        self.data_mode = data_mode

    def evaluate_application(self, application_data: dict) -> dict:
        started = time.perf_counter()
        app_id = str(application_data.get("application_id") or "UNKNOWN")
        checks, details = [], {"data_mode":self.data_mode}
        risk, compliance, features, model = None, None, None, None
        stage = "policy_configuration"

        def passed(name, message):
            checks.append(DecisionCheck(name=name, status="PASS", code=f"{name.upper()}_PASSED", message=message))

        def finish():
            record = finalize_decision(app_id, checks, **details)
            attribution = None
            if record.decision != "REVIEW_REQUIRED" and self.data_mode != "SYNTHETIC_DEMO":
                # Optional model attribution cannot generate or change a lending outcome.
                try:
                    from agents.xai_agent import explain_decision
                    attribution = explain_decision(record, features, model)["raw_data"]
                except Exception:
                    logger.warning("[%s] Optional model attribution unavailable", app_id, exc_info=True)
            return project_record(record, risk=risk, compliance=compliance,
                                  processing_ms=max(0.001, (time.perf_counter() - started) * 1000),
                                  attribution=attribution)

        try:
            policy_blob = (ROOT / "rules/decision_policy.json").read_bytes()
            policy = DecisionPolicy.model_validate_json(policy_blob)
            rules = load_rules(str(ROOT / "rules/rule_base.yaml"))
            rules_blob = json.dumps(rules.model_dump(mode="json"), sort_keys=True).encode()
            details["policy_version"] = f"{rules.version}/{policy.version}/{artifact_version(rules_blob + policy_blob)}"

            stage = "input_evidence"
            application, metrics, issues = normalize_evidence(application_data, policy.supported_products)
            details["financial_metrics"] = metrics
            if issues:
                checks.extend(issues)
                return finish()
            passed(stage, "Explicit evidence present; supplied ratios agree with calculated loan terms.")

            stage = "hard_policy"
            if application["loan_type"] not in rules.products:
                raise ValueError("Product has no executable policy")
            hard = evaluate_hard_constraints(application, application["loan_type"], rules)
            compliance = {
                "is_compliant": hard.is_compliant, "compliance_score": 0.0,
                "hard_violations": [v.model_dump() for v in hard.violations],
                "hard_warnings": [v.model_dump() for v in hard.warnings],
                "soft_violations": [], "loan_type": application["loan_type"],
                "rules_applied": hard.rules_applied, "rag_guidelines_used": [],
                "explanation": "Hard policy checks completed; remaining checks may require review.",
            }
            if not hard.is_compliant or hard.violations or hard.warnings:
                messages = [v.message for v in (*hard.violations, *hard.warnings)]
                checks.append(DecisionCheck(name=stage, status="FAILED", code="POLICY_REVIEW_REQUIRED",
                                            message="; ".join(messages) or "Hard policy did not pass."))
            else:
                passed(stage, "All configured hard policy checks passed.")

            stage = "policy_retrieval"
            rule_values = {name: (getattr(rules.global_rules, name) if name == "AML_PEP_POLICY"
                                  else getattr(rules.products[application["loan_type"]], name))
                           for name in hard.rules_applied}
            guidelines = retrieve_feature_guidelines(application, rule_values=rule_values)
            if "evidence_result" in guidelines:
                details["policy_evidence"] = EvidenceResult.model_validate(guidelines["evidence_result"])
            if guidelines.get("retrieval_status") != "complete":
                raise ValueError("Required policy evidence could not be retrieved")
            evidence = EvidenceResult.model_validate(guidelines["evidence_result"])
            if evidence.context.product != application["loan_type"] or evidence.context.jurisdiction != rules.jurisdiction:
                raise ValueError("Policy evidence context differs from the executable rules")
            validate_result(evidence, rule_values)
            details["policy_evidence"] = evidence
            details["policy_version"] += "/evidence:" + evidence.snapshot_sha256
            bound = {b.rule: b for b in evidence.bindings}
            for violation in (*compliance["hard_violations"], *compliance["hard_warnings"]):
                binding = bound[violation["rule_type"]]
                violation.update(source_type=binding.source_type, evidence_ids=list(binding.evidence_ids))
            passed(stage, "Reviewed applicable evidence and executable rule bindings verified.")
            if not hard.is_compliant or hard.violations or hard.warnings:
                return finish()

            stage = "cashflow_verification"
            cash, limits = assess_cashflow(application)
            details["cashflow_assessment"] = cash
            if cash.status != "PASS":
                checks.append(DecisionCheck(name=stage, status="FAILED", code="CASHFLOW_REVIEW_REQUIRED",
                                            message="Cash-flow verification requires review; see the recorded evidence reason codes."))
                return finish()
            if cash.policy_evidence and (cash.policy_evidence.snapshot_sha256 != evidence.snapshot_sha256
                                         or cash.policy_evidence.context != evidence.context):
                raise ValueError("Cash-flow and underwriting policies must use the same reviewed snapshot/context")
            passed(stage, "Active consent and authenticated recurring income, debt and expense evidence verified.")

            stage = "cashflow_affordability"
            # Recompute every dependent ratio and rule using conservative verified values.
            verified = {k: v for k, v in application.items() if k not in
                        {"proposed_emi_inr", "foir_total_obligations_pct", "ltv_ratio", "sanctioned_amount_inr"}}
            verified.update(monthly_income_inr=cash.monthly_income_inr,
                            existing_monthly_obligations_inr=cash.monthly_obligations_inr,
                            essential_monthly_expenses_inr=cash.living_expenses_inr)
            application, metrics, issues = normalize_evidence(verified, policy.supported_products)
            details["financial_metrics"] = metrics
            if issues:
                raise ValueError("Verified cash-flow values could not be normalized")
            rechecked = evaluate_hard_constraints(application, application["loan_type"], rules)
            cash = stress_test(cash, application, limits)
            details["cashflow_assessment"] = cash
            if cash.status != "PASS" or not rechecked.is_compliant or rechecked.violations or rechecked.warnings:
                checks.append(DecisionCheck(name=stage, status="FAILED", code="CASHFLOW_AFFORDABILITY_REVIEW",
                    message="Verified financial values or affordability stresses require policy review."))
                return finish()
            passed(stage, "Verified values pass hard policy, disposable income and all affordability stresses.")

            stage = "soft_compliance"
            candidate = (self.soft_compliance or check_rbi_compliance)(application, guidelines, hard_result=rechecked)
            if candidate.get("evaluation_status") != "complete":
                raise ValueError("Soft compliance did not complete")
            from api.schemas import ComplianceResult
            compliance = ComplianceResult.model_validate(candidate).model_dump(mode="json")
            # LLM concerns are review evidence; they never approve or reject a loan.
            if (compliance.get("is_compliant") is not True or compliance.get("soft_violations")
                    or compliance.get("hard_violations") or compliance.get("hard_warnings")):
                checks.append(DecisionCheck(name=stage, status="FAILED", code="SOFT_POLICY_REVIEW_REQUIRED",
                                            message="Soft policy concerns require a loan officer's review."))
                return finish()
            passed(stage, "Soft compliance completed without identified concerns.")

            stage = "risk_assessment"
            from api.schemas import RiskAssessment
            risk = RiskAssessment.model_validate(compute_risk_score(application)).model_dump(mode="json")
            score = risk["risk_score_10"]
            if score is None or not math.isfinite(score) or risk["grade"] is None:
                raise ValueError("Risk assessment did not produce a valid score and grade")
            passed(stage, "Supplementary risk assessment completed; model threshold determines eligibility.")

            stage = "model_deployment"
            serving_model = load_serving_model(application, data_mode=self.data_mode)
            reference = serving_model.reference
            pd_evidence = validate_pd_policy_from_reference(serving_model, evidence)
            details.update(model_reference=reference, outcome_definition=reference.outcome_definition,
                           pd_threshold=reference.pd_threshold, model_name=reference.model_name,
                           model_version=reference.model_version, preprocessing_version=reference.preprocessing_version,
                           pd_policy_evidence=pd_evidence, score_semantics="DEFAULT_PROBABILITY")
            passed(stage, "Reviewed calibrated PD release, target, threshold and validation provenance verified.")
            stage = "preprocessing"
            features, details["preprocessing_version"] = (self.preprocessor or preprocess_application)(application, serving_model)
            passed(stage, "Versioned preprocessing artifact produced finite, aligned features.")

            stage = "model_prediction"
            probability, model, version = (self.predictor or predict_application)(features, serving_model)
            if not math.isfinite(probability) or not 0 <= probability <= 1:
                raise ValueError("Invalid calibrated default probability")
            if version != reference.model_version or details["preprocessing_version"] != reference.preprocessing_version:
                raise ValueError("PD score differs from its pinned model release")
            details.update(default_probability=probability, model_version=version)
            passed(stage, "The fitted preprocessing, base model and calibrator produced a valid PD.")
            stage = "model_monitoring"
            monitor = assess_monitoring(application, model_version=version,
                preprocessing_version=details["preprocessing_version"], expected_evidence=evidence,
                score_semantics="DEFAULT_PROBABILITY", outcome_definition=reference.outcome_definition)
            details["monitoring_assessment"] = monitor
            if monitor.status != "PASS":
                checks.append(DecisionCheck(name=stage,status="FAILED",code="MONITORING_REVIEW_REQUIRED",
                    message="Model monitoring requires manual review; see the recorded findings."))
                return finish()
            passed(stage, "Version-matched monitoring controls passed; no active cohort alerts or individual range concerns.")
            return finish()

        except Exception:
            logger.exception("[%s] Required check '%s' did not complete", app_id, stage)
            if stage == "risk_assessment":
                risk = None
            checks[:] = [check for check in checks if check.name != stage]
            checks.append(DecisionCheck(name=stage, status="ERROR", code=f"{stage.upper()}_UNAVAILABLE",
                                        message=f"Required check '{stage}' could not complete; manual review is required."))
            return finish()
