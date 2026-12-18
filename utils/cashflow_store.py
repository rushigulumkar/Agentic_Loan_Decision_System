"""Live consent checks: references never confer permission by themselves."""
from datetime import datetime,timezone
from utils.db_utils import SessionLocal
from utils.review_models import CashflowConsent,CashflowEvidence
from agents.cashflow import Statement,verify_signature,verify_payload,EvidenceError
from rules.policy_evidence import digest


def naive(value):return value.astimezone(timezone.utc).replace(tzinfo=None)


def validate_consent(consent,statement,tenant,subject,now=None):
    now=now or datetime.utcnow()
    if consent.tenant_id!=tenant or consent.subject_id!=subject or statement.subject_id!=subject or statement.tenant_id!=tenant:
        raise ValueError("Consent subject/tenant differs from application")
    if consent.id!=statement.consent_id or consent.provider_id!=statement.provider_id:raise ValueError("Wrong provider consent")
    if consent.revoked_at:
        raise EvidenceError("CASHFLOW_CONSENT_REVOKED","Cash-flow consent was revoked; obtain new borrower authorization before re-evaluation.")
    if not consent.granted_at<=now<consent.expires_at:
        raise EvidenceError("CASHFLOW_CONSENT_EXPIRED","Cash-flow consent is not currently valid; obtain a current borrower authorization.")
    if consent.purpose!="CREDIT_UNDERWRITING":raise ValueError("Consent is not active for underwriting")
    if not consent.granted_at<=naive(statement.fetched_at)<consent.expires_at or naive(statement.fetched_at)>now:
        raise ValueError("Statement collected outside consent validity")
    if set(statement.account_refs)!=set(consent.account_refs):raise ValueError("Authorized account coverage differs")
    if statement.coverage_start<consent.data_start.date() or statement.coverage_end>consent.data_end.date():
        raise ValueError("Statement exceeds consented data window")


def verify_receipt(consent):
    """Check the stored signed receipt against the effective ledger scope."""
    receipt=consent.attestation
    verify_payload(consent.provider_id,receipt,consent.signature)
    if digest(receipt)!=consent.request_hash:raise ValueError("Consent receipt integrity failure")
    for key,value in (("tenant_id",consent.tenant_id),("subject_id",consent.subject_id),
                      ("provider_id",consent.provider_id),("purpose",consent.purpose),
                      ("consent_evidence_ref",consent.evidence_ref),("account_refs",consent.account_refs)):
        if receipt[key]!=value:raise ValueError("Consent scope differs from signed receipt")
    for key in ("data_start","data_end","expires_at"):
        if naive(datetime.fromisoformat(receipt[key].replace("Z","+00:00")))!=getattr(consent,key):
            raise ValueError("Consent validity differs from signed receipt")


def load_evidence(application):
    tenant=application["_tenant_id"];subject=application["borrower_subject_id"];reference=application["cashflow_evidence_id"]
    with SessionLocal() as db:
        row=db.query(CashflowEvidence).filter_by(id=reference,tenant_id=tenant).first()
        if not row:raise ValueError("Statement evidence unavailable")
        consent=db.query(CashflowConsent).filter_by(id=row.consent_id,tenant_id=tenant).first()
        if not consent:raise ValueError("Consent unavailable")
        verify_receipt(consent)
        statement=Statement.model_validate(row.payload)
        if digest(statement.model_dump(mode="json"))!=row.payload_sha256:raise ValueError("Statement integrity failure")
        verify_signature(statement,row.signature)
        validate_consent(consent,statement,tenant,subject)
        db.expunge(consent)
        return statement,consent,row.id,row.payload_sha256


def verify_current_cashflow(application,assessment):
    statement,consent,identifier,checksum=load_evidence(application)
    if identifier!=assessment.evidence_id or checksum!=assessment.evidence_sha256 or consent.version!=assessment.consent_version:
        raise ValueError("Cash-flow consent/evidence changed; re-evaluate")
    from agents.cashflow import Limits,analyze
    from agents.decision_engine import ROOT
    from rules.policy_evidence import validate_result
    limits=Limits.model_validate_json((ROOT/"rules/cashflow_policy.json").read_text())
    if assessment.policy_evidence is None:raise ValueError("Cash-flow policy evidence missing")
    current=assessment.policy_evidence.model_copy(update={"context":assessment.policy_evidence.context.model_copy(update={"as_of":datetime.now(timezone.utc).date()})})
    validate_result(current,{"CASHFLOW_LIMITS":limits.model_dump(mode="json")})
    if analyze(statement,application,limits).status!="PASS":
        raise ValueError("Cash-flow evidence is stale or inconsistent; re-evaluate")


def fence_consent(db,consent_id,tenant,version):
    """Serialize use with revocation; caller commits audit and releases this lock together."""
    now=datetime.utcnow()
    changed=db.query(CashflowConsent).filter(
        CashflowConsent.id==consent_id,CashflowConsent.tenant_id==tenant,
        CashflowConsent.version==version,CashflowConsent.revoked_at.is_(None),
        CashflowConsent.granted_at<=now,CashflowConsent.expires_at>now).update(
            {"version":CashflowConsent.version},synchronize_session=False)
    if changed!=1:raise ValueError("Consent expired or was revoked; re-evaluate")


def fence_assessment(db,application,assessment):
    if assessment is None or assessment.status!="PASS":return
    verify_current_cashflow(application,assessment)
    fence_consent(db,assessment.consent_id,application["_tenant_id"],assessment.consent_version)


def guard_response(db,application,response):
    """A revoked/expired consent during inference yields a canonical review snapshot."""
    from agents.decision_engine import review_response
    from api.routes.evaluate import _normalize_to_schema
    from api.schemas import FinalDecisionResponse
    cash=response.decision_record.cashflow_assessment
    try:fence_assessment(db,application,cash)
    except (ValueError,KeyError,TypeError,OSError):
        raw=review_response(application["application_id"],"CASHFLOW_CONSENT_CHANGED",
            "Cash-flow consent or evidence changed during assessment; obtain current evidence and re-evaluate.")
        return FinalDecisionResponse(**_normalize_to_schema(raw,application["application_id"]))
    return response
