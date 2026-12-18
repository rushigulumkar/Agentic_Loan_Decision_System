"""Additive tables: original decision audits are never rewritten by reviewers."""
from datetime import datetime
from sqlalchemy import Column, String, Integer, DateTime, JSON, Text, UniqueConstraint
from utils.db_utils import Base


class ReviewCase(Base):
    __tablename__ = "review_cases"
    application_id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    status = Column(String(32), nullable=False, index=True)
    assignee = Column(String(128), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    original_response = Column(JSON, nullable=False)
    current_response = Column(JSON, nullable=False)
    application_data = Column(JSON, nullable=False)


class ReviewEvent(Base):
    __tablename__ = "review_events"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    application_id = Column(String(64), nullable=False, index=True)
    request_id = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    actor = Column(String(128), nullable=False)
    actor_roles = Column(JSON, nullable=False)
    action = Column(String(32), nullable=False)
    justification = Column(Text, nullable=False)
    reason_codes = Column(JSON, nullable=False)
    evidence_refs = Column(JSON, nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow, nullable=False)
    before_version = Column(Integer, nullable=False)
    after_version = Column(Integer, nullable=False)
    prior_decision_id = Column(String(64), nullable=False)
    resulting_response = Column(JSON, nullable=False)
    application_data = Column(JSON, nullable=False)
    result = Column(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "request_id", name="uq_review_request"),)


class EvaluationRequest(Base):
    __tablename__ = "evaluation_requests"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False)
    request_key = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    application_id = Column(String(64), nullable=False)
    owner = Column(String(64), nullable=False)
    lease_until = Column(DateTime, nullable=False)
    status = Column(String(20), nullable=False)
    response = Column(JSON, nullable=True)
    __table_args__ = (UniqueConstraint("tenant_id", "request_key", name="uq_evaluation_request"),)


class RecourseRun(Base):
    __tablename__ = "recourse_runs"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    application_id = Column(String(64), nullable=False, index=True)
    actor = Column(String(128), nullable=False)
    request_id = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    base_version = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    request = Column(JSON, nullable=False)
    base_response = Column(JSON, nullable=False)
    base_application_data = Column(JSON, nullable=False)
    report = Column(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "request_id", name="uq_recourse_request"),)


class CashflowConsent(Base):
    __tablename__="cashflow_consents"
    id=Column(String(64),primary_key=True)
    tenant_id=Column(String(128),nullable=False,index=True)
    subject_id=Column(String(128),nullable=False)
    provider_id=Column(String(128),nullable=False)
    request_id=Column(String(128),nullable=False)
    request_hash=Column(String(64),nullable=False)
    actor=Column(String(128),nullable=False)
    purpose=Column(String(64),nullable=False)
    evidence_ref=Column(String(512),nullable=False)
    attestation=Column(JSON,nullable=False)
    signature=Column(String(64),nullable=False)
    account_refs=Column(JSON,nullable=False)
    data_start=Column(DateTime,nullable=False)
    data_end=Column(DateTime,nullable=False)
    granted_at=Column(DateTime,nullable=False)
    expires_at=Column(DateTime,nullable=False)
    revoked_at=Column(DateTime,nullable=True)
    revoked_by=Column(String(128),nullable=True)
    version=Column(Integer,nullable=False,default=1)
    __table_args__=(UniqueConstraint("tenant_id","request_id",name="uq_cashflow_consent_request"),)


class CashflowEvidence(Base):
    __tablename__="cashflow_evidence"
    id=Column(String(64),primary_key=True)
    tenant_id=Column(String(128),nullable=False,index=True)
    consent_id=Column(String(64),nullable=False,index=True)
    provider_id=Column(String(128),nullable=False)
    provider_statement_id=Column(String(128),nullable=False)
    actor=Column(String(128),nullable=False)
    payload_sha256=Column(String(64),nullable=False)
    signature=Column(String(64),nullable=False)
    payload=Column(JSON,nullable=False)
    created_at=Column(DateTime,nullable=False,default=datetime.utcnow)
    __table_args__=(UniqueConstraint("tenant_id","provider_id","provider_statement_id",name="uq_cashflow_statement"),)


class MonitoringBaseline(Base):
    __tablename__ = "monitoring_baselines"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    version = Column(String(128), nullable=False)
    checksum = Column(String(64), nullable=False)
    artifact = Column(JSON, nullable=False)
    policy = Column(JSON, nullable=False)
    reviewed_by = Column(String(128), nullable=False)
    evidence_ref = Column(String(512), nullable=False)
    justification = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "version", name="uq_monitor_baseline_version"),)


class MonitoringDeployment(Base):
    __tablename__ = "monitoring_deployments"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    product = Column(String(32), nullable=False)
    model_version = Column(String(128), nullable=False)
    preprocessing_version = Column(String(128), nullable=False)
    baseline_id = Column(String(64), nullable=False)
    generation = Column(Integer, nullable=False, default=1)
    activated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    latest_report_id = Column(String(64), nullable=True)
    __table_args__ = (UniqueConstraint("tenant_id", "product", "model_version", "preprocessing_version", name="uq_monitor_deployment"),)


class MonitoringObservation(Base):
    __tablename__ = "monitoring_observations"
    decision_id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    application_id = Column(String(64), nullable=False, index=True)
    product = Column(String(32), nullable=False)
    model_version = Column(String(128), nullable=False, index=True)
    preprocessing_version = Column(String(128), nullable=False)
    observed_at = Column(DateTime, nullable=False)
    payload = Column(JSON, nullable=False)


class MonitoringSubject(Base):
    __tablename__ = "monitoring_subjects"
    application_id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    decision_id = Column(String(64), nullable=False)


class MonitoringReport(Base):
    __tablename__ = "monitoring_reports"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    deployment_id = Column(String(64), nullable=False, index=True)
    baseline_id = Column(String(64), nullable=False)
    baseline_sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    input_sha256 = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False)


class MonitoringAlert(Base):
    __tablename__ = "monitoring_alerts"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    deployment_id = Column(String(64), nullable=False, index=True)
    report_id = Column(String(64), nullable=False)
    code = Column(String(128), nullable=False)
    metric = Column(String(128), nullable=False)
    status = Column(String(32), nullable=False, default="OPEN")
    finding = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    resolved_at = Column(DateTime, nullable=True)


class MonitoringOutcome(Base):
    __tablename__ = "monitoring_outcomes"
    application_id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    booking_decision_id = Column(String(64), nullable=False)
    defaulted = Column(Integer, nullable=False)
    booked_at = Column(DateTime, nullable=False)
    observed_until = Column(DateTime, nullable=False)
    horizon_days = Column(Integer, nullable=False)
    horizon_months = Column(Integer, nullable=True)
    dpd_threshold = Column(Integer, nullable=False)
    source_ref = Column(String(512), nullable=False)
    actor = Column(String(128), nullable=False)


class MonitoringEvent(Base):
    __tablename__ = "monitoring_events"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    request_id = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    actor = Column(String(128), nullable=False)
    action = Column(String(64), nullable=False)
    justification = Column(Text, nullable=False)
    evidence_refs = Column(JSON, nullable=False)
    result = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "request_id", name="uq_monitor_event_request"),)


class PDDeployment(Base):
    __tablename__ = "pd_model_deployments"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    product = Column(String(32), nullable=False)
    release_id = Column(String(128), nullable=False)
    release_sha256 = Column(String(64), nullable=False)
    generation = Column(Integer, nullable=False)
    activated_by = Column(String(128), nullable=False)
    activated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "product", name="uq_pd_deployment_scope"),)


class PDDeploymentEvent(Base):
    __tablename__ = "pd_model_deployment_events"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    request_id = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    actor = Column(String(128), nullable=False)
    justification = Column(Text, nullable=False)
    evidence_ref = Column(String(512), nullable=False)
    result = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "request_id", name="uq_pd_deployment_request"),)


class ApplicantFile(Base):
    """Borrower-portal access and messages; never stores the full identity number."""
    __tablename__ = "applicant_files"
    application_id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    pin_hash = Column(String(256), nullable=False)
    applicant_name = Column(String(200), nullable=False)
    id_type = Column(String(16), nullable=False)
    id_last4 = Column(String(4), nullable=False)
    message = Column(Text, nullable=True)
    message_at = Column(DateTime, nullable=True)
    offer = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ApplicantBankLink(Base):
    """One-time handle for bank evidence fetched under the borrower's consent."""
    __tablename__ = "applicant_bank_links"
    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    subject_id = Column(String(128), nullable=False)
    evidence_id = Column(String(128), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    used_at = Column(DateTime, nullable=True)
