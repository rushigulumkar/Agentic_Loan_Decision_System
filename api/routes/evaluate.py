"""
api/routes/evaluate.py
======================
POST /api/v1/evaluate  — core loan evaluation endpoint

Key responsibility: bridge the orchestrator's flat response dict into the
strict FinalDecisionResponse Pydantic schema via _normalize_to_schema().
Every evaluation is also persisted to Neon Postgres for audit.
"""

import os
import uuid
import logging
import asyncio
from datetime import datetime
from typing import Dict, Any

from fastapi import APIRouter, Depends, HTTPException, status, Request, Header
from sqlalchemy.orm import Session

from api.schemas import (
    LoanApplicationRequest,
    FinalDecisionResponse,
    ErrorResponse,
    create_error_response,
)
from utils.db_utils import get_db, log_decision
from api.auth import Principal, require
from utils.review_models import ReviewCase
from utils.evaluation_requests import reserve, complete

logger = logging.getLogger(__name__)
router = APIRouter()

# ── Orchestrator singleton ────────────────────────────────────────────────

_orchestrator = None

def _get_orchestrator():
    global _orchestrator
    if _orchestrator is None:
        from agents.orchestrator import LoanDecisionOrchestrator
        _orchestrator = LoanDecisionOrchestrator()
        logger.info("✅ LoanDecisionOrchestrator initialised")
    return _orchestrator


# ── Schema normalisation ──────────────────────────────────────────────────
# Maps the orchestrator's internal dict into FinalDecisionResponse's exact shape.
# This isolates schema-breaking changes in the orchestrator from the API contract.

def _normalize_to_schema(raw: Dict[str, Any], application_id: str) -> Dict[str, Any]:
    """Project the authoritative record. Legacy/conflicting outcome fields are ignored."""
    from agents.decision_engine import parse_record, project_record, review_response,score_probabilities
    try:
        record = parse_record(raw["decision_record"])
        if record.application_id != application_id:
            raise ValueError("Decision record belongs to a different application")
        canonical = project_record(
            record, risk=raw.get("risk_assessment"), compliance=raw.get("compliance_result"),
            processing_ms=raw.get("processing_time_ms", 0),
            attribution=raw.get("explanations", {}).get("raw_data"),
        )
    except (KeyError, TypeError, ValueError):
        canonical = review_response(application_id, "INVALID_DECISION_RECORD",
                                    "The decision record could not be verified; manual review is required.")
        record = parse_record(canonical["decision_record"])

    explanation = canonical["explanations"]
    probability = record.approval_probability
    return {
        "decision_record": canonical["decision_record"],
        "decision": record.decision,
        "decision_reason": canonical["decision_reason"],
        "confidence_score": canonical["confidence_score"],
        "approval_probability": probability,
        "default_probability":record.default_probability,"non_default_probability":record.non_default_probability,
        "pd_threshold":record.pd_threshold,"score_semantics":record.score_semantics,
        "risk_assessment": canonical["risk_assessment"],
        "compliance_result": canonical["compliance_result"],
        "xai_report": {
            "model_used": record.model_name,
            "prediction_probability": score_probabilities(record),
            "shap_summary": explanation["raw_data"],
            "lime_explanation": [],
            "customer_summary": explanation["user_explanation"],
            "regulator_summary": explanation["regulator_explanation"],
            "top_features": [item["feature"] for item in explanation["raw_data"]["shap_top_features"]],
        },
        "metadata": {
            "processing_time_ms": canonical["processing_time_ms"],
            "model_version": record.model_version,
            "decision_id": record.decision_id,
            "timestamp": record.timestamp,
            "short_circuited": record.model_probability is None,
        },
        "loan_eligible": record.loan_eligible,
        "selected_model": record.model_name,
    }


# ── Helpers ───────────────────────────────────────────────────────────────

def _safe_float(v, default=0.0):
    try:    return float(v) if v is not None else default
    except: return default

def _safe_int(v, default=0):
    try:    return int(v) if v is not None else default
    except: return default

def _extract_violations(result: dict) -> list:
    out = []
    for v in result.get("compliance_result", {}).get("hard_violations", []):
        out.append(v if isinstance(v, dict) else vars(v))
    for v in result.get("compliance_result", {}).get("soft_violations", []):
        out.append(v if isinstance(v, dict) else vars(v))
    return out

def _build_db_payload(app_id, req_data, result, llm_provider):
    ra = result.get("risk_assessment", {})
    cr = result.get("compliance_result", {})
    metrics = result["decision_record"].get("financial_metrics") or {}
    return dict(
        application_id   = app_id,
        decision         = str(result.get("decision", "UNKNOWN")).upper(),
        confidence       = _safe_float(result.get("confidence_score")),
        model_used       = str(result.get("selected_model", "unknown")),
        risk_score       = _safe_float(ra.get("risk_score_10"), None),
        risk_grade       = ra.get("grade"),
        compliance_status= cr.get("evaluation_status", "REVIEW"),
        compliance_score = _safe_float(cr.get("compliance_score")),
        hard_violations  = len(cr.get("hard_violations", [])),
        loan_type        = str(req_data.get("loan_type", "unknown")),
        requested_amount = _safe_float(req_data.get("requested_amount_inr")),
        bureau_score     = _safe_int(req_data.get("bureau_score"), None),
        foir_pct         = _safe_float(metrics.get("foir_total_obligations_pct"), None),
        raw_request      = req_data,
        raw_response     = result,
        llm_provider     = llm_provider,
    )


# ── Main endpoint ─────────────────────────────────────────────────────────

@router.post(
    "/evaluate",
    response_model  = FinalDecisionResponse,
    status_code     = status.HTTP_200_OK,
    summary         = "Evaluate a loan application",
    description     = (
        "Runs the full agentic pipeline:\n"
        "1. Preprocessing\n"
        "2. Hard-constraint guardrail (short-circuit on violations)\n"
        "3. RAG soft compliance (Groq + Chroma Cloud)\n"
        "4. Risk scoring\n"
        "5. Decision + SHAP/LIME explanations\n\n"
        "Every evaluation is persisted to Neon Postgres for audit."
    ),
    responses={
        400: {"model": ErrorResponse, "description": "Invalid input"},
        422: {"model": ErrorResponse, "description": "Validation error"},
        500: {"model": ErrorResponse, "description": "Pipeline error"},
    },
)
async def evaluate_loan_application(
    request_body: LoanApplicationRequest,
    request:      Request,
    db:           Session = Depends(get_db),
    principal: Principal = Depends(require("integrator")),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> FinalDecisionResponse:

    application_data = request_body.model_dump(mode="json", exclude_unset=True)
    application_data["_tenant_id"] = principal.tenant_id
    try:
        reservation, owner = reserve(db, principal.tenant_id, idempotency_key or uuid.uuid4().hex, application_data)
    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise HTTPException(503,"Evaluation could not be reserved")
    if owner is None:
        return FinalDecisionResponse.model_validate(reservation.response)
    application_id = reservation.application_id
    application_data["application_id"] = application_id

    llm_provider = (
        "groq"   if os.getenv("GROQ_API_KEY")  else
        "openai" if os.getenv("OPENAI_API_KEY") else
        "mock"
    )

    # ── 1. Run orchestrator ───────────────────────────────────────────────
    try:
        orch = _get_orchestrator()
        loop = asyncio.get_event_loop()
        raw: dict = await asyncio.wait_for(loop.run_in_executor(
            None, orch.evaluate_application, application_data
        ), timeout=90)
    except Exception:
        from agents.decision_engine import review_response
        logger.exception("Required evaluation failed [%s]", application_id)
        raw = review_response(application_id, "PIPELINE_UNAVAILABLE",
                              "Required evaluation could not complete; manual review is required.")

    # ── 2. Normalise → FinalDecisionResponse ─────────────────────────────
    try:
        normalised = _normalize_to_schema(raw, application_id)
        response   = FinalDecisionResponse(**normalised)
    except Exception as exc:
        from agents.decision_engine import review_response
        logger.error("Response validation failed [%s]: %s", application_id, exc)
        fallback = review_response(application_id, "RESPONSE_VALIDATION_UNAVAILABLE",
                                   "Evaluation output could not be validated; manual review is required.")
        response = FinalDecisionResponse(**_normalize_to_schema(fallback, application_id))

    # ── 3. Commit the exact public response before returning a decision ──
    try:
        from utils.cashflow_store import guard_response
        response = guard_response(db, application_data, response)
        from serving.service import guard_response as guard_model
        response = guard_model(db, principal.tenant_id, application_data, response)
        from monitoring.service import guard_response as guard_monitoring, store_observation
        response = guard_monitoring(db, principal.tenant_id, application_data, response)
        public_result = response.model_dump(mode="json")
        store_observation(db, principal.tenant_id, application_data, public_result)
        complete(db, reservation, owner, public_result)
        payload   = _build_db_payload(application_id, application_data, public_result, llm_provider)
        log_entry = log_decision(
            db=db,
            violations=_extract_violations(public_result),
            processing_ms=_safe_int(public_result["metadata"]["processing_time_ms"]),
            commit=False,
            **payload,
        )
        db.add(ReviewCase(application_id=application_id,tenant_id=principal.tenant_id,
            status="OPEN" if response.decision.value == "REVIEW_REQUIRED" else "AUTO_DECIDED",
            version=1,original_response=public_result,current_response=public_result,application_data=application_data))
        db.commit()
        logger.info("✅ Persisted [%s] row=%s decision=%s",
                    application_id, log_entry.id, payload["decision"])
    except HTTPException:
        db.rollback()
        raise
    except Exception as db_exc:
        db.rollback()
        try:
            from datetime import datetime
            from utils.review_models import EvaluationRequest
            db.query(EvaluationRequest).filter_by(id=reservation.id,owner=owner,status="PENDING").update({"lease_until":datetime.utcnow()},synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()
        logger.error("Audit persistence failed [%s]: %s", application_id, db_exc)
        raise HTTPException(status_code=503, detail="Decision could not be recorded. Please retry later.")

    logger.info("◀ [%s] decision=%s confidence=%.2f",
                application_id, response.decision, response.confidence_score)
    return response


# ── Audit endpoints ───────────────────────────────────────────────────────

@router.get("/history", summary="Tenant decision history", tags=["Audit"])
def get_decision_history(limit:int=50, db:Session=Depends(get_db),
                         principal:Principal=Depends(require("auditor","reviewer","supervisor"))):
    cases=db.query(ReviewCase).filter_by(tenant_id=principal.tenant_id).order_by(ReviewCase.created_at.desc()).limit(max(1,min(limit,200))).all()
    return {"count":len(cases),"decisions":[{"application_id":c.application_id,
        "decision":c.current_response["decision"],"version":c.version,"status":c.status} for c in cases]}


@router.get("/stats", tags=["Audit"])
def get_stats(db:Session=Depends(get_db),principal:Principal=Depends(require("auditor","reviewer","supervisor"))):
    cases=db.query(ReviewCase).filter_by(tenant_id=principal.tenant_id).all()
    approved=sum(c.current_response["decision"]=="APPROVED" for c in cases)
    rejected=sum(c.current_response["decision"]=="REJECTED" for c in cases)
    return {"total_evaluations":len(cases),"approved":approved,"rejected":rejected,
        "review":len(cases)-approved-rejected,"approval_rate_pct":approved/len(cases)*100 if cases else 0}
