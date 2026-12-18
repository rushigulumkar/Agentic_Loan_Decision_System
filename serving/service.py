"""Load only a reviewed, hash-pinned PD bundle from the server-controlled registry."""
import io
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from pipeline.model_bundle import PDModelBundle
from pipeline.real_data import TrainingConfig, prepare_features
from rules.policy_evidence import digest
from serving.contracts import PDRelease, ModelReference

ROOT=Path(__file__).resolve().parents[1]


def sha(blob):
    import hashlib
    return hashlib.sha256(blob).hexdigest()


def registry_root():
    configured=Path(os.environ.get("PD_RELEASE_ROOT") or ROOT/"artifacts/pd_releases")
    return configured.resolve() if configured.is_absolute() else (ROOT/configured).resolve()


def read_release(release_id,*,expected_checksum=None,data_mode="LIVE"):
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}",release_id):raise ValueError("Invalid release ID")
    root=registry_root();directory=(root/release_id).resolve()
    if not directory.is_relative_to(root):raise ValueError("Release leaves the controlled registry")
    envelope=json.loads((directory/"release.json").read_text(encoding="utf-8"))
    release=PDRelease.model_validate(envelope["release"])
    checksum=digest(release.model_dump(mode="json"))
    if release.release_id!=release_id or envelope["sha256"]!=checksum or expected_checksum and checksum!=expected_checksum:
        raise ValueError("PD release integrity failure")
    now=datetime.now(timezone.utc)
    if not release.created_at<=now<release.valid_until:raise ValueError("PD release is not currently valid")
    if release.data_mode!=data_mode:raise ValueError("Synthetic default-risk artifacts cannot serve live lending")
    manifest_blob=(directory/"run_manifest.json").read_bytes();report_blob=(directory/"final_test_report.json").read_bytes()
    if sha(manifest_blob)!=release.run_manifest_sha256 or sha(report_blob)!=release.final_report_sha256:
        raise ValueError("PD release validation provenance changed")
    manifest=json.loads(manifest_blob);report=json.loads(report_blob)
    config=TrainingConfig.model_validate(manifest["config"])
    from pipeline.train_real import environment
    current_environment=environment()
    if (manifest["environment"]["packages"]!=current_environment["packages"]
        or manifest["environment"]["python"].split(".")[:2]!=current_environment["python"].split(".")[:2]):
        raise ValueError("Serving dependencies differ from the validated model environment")
    artifact=manifest["artifacts"][manifest["selected_model"]]
    if (manifest["run_id"]!=release.run_id or report["run_id"]!=release.run_id or config.product!=release.product
        or manifest["status"]!="TRAINED_SELECTION_LOCKED" or report["status"]!="FINAL_TEST_EVALUATED"
        or not report["selection_locked_before_test"] or not report["test_policy_meets_point_estimate_constraints"]
        or manifest["policy_status"]!="FEASIBLE" or manifest["selected_pd_threshold"]!=release.pd_threshold
        or manifest["target_semantics"]!="1=default; approve_when_pd_le_threshold"
        or artifact["sha256"]!=release.artifact_sha256 or config.outcome.model_dump()!=release.outcome_definition.model_dump()
        or report["selected_model"]!=manifest["selected_model"] or report["data_sha256"]!=manifest["data_sha256"]
        or config.source_type!=("real" if data_mode=="LIVE" else "synthetic_fixture")
        or manifest["data_sha256"]!=release.source_data_sha256):
        raise ValueError("PD release does not match its locked, successful validation run")
    blob=(directory/"model.joblib").read_bytes()
    if sha(blob)!=release.artifact_sha256:raise ValueError("PD model artifact hash changed")
    bundle=_bundle(blob)
    if (bundle.target_semantics!="1=default_within_outcome_horizon; 0=nondefault"
        or bundle.run_id!=release.run_id or bundle.model_name!=release.model_name or bundle.pd_threshold!=release.pd_threshold
        or [f.model_dump(mode="json") for f in bundle.feature_specs]!=list(release.feature_specs)
        or [f.model_dump(mode="json") for f in config.features]!=list(release.feature_specs)
        or bundle.outcome_definition!=release.outcome_definition.model_dump()
        or bundle.calibrator.method!=release.calibration_method
        or bundle.calibrator.fitted_rows_!=release.calibration_rows):
        raise ValueError("PD bundle, calibration and deployment metadata disagree")
    if release.preprocessing_version!="sha256:"+digest({"bundle_sha256":sha(blob),"features":list(release.feature_specs)}):
        raise ValueError("The fitted preprocessing fingerprint is invalid")
    return release,checksum,bundle


@lru_cache(maxsize=3)
def _bundle(blob):
    value=joblib.load(io.BytesIO(blob))
    if not isinstance(value,PDModelBundle):raise ValueError("An approval classifier is not a calibrated PD bundle")
    return value


@dataclass(frozen=True)
class ServingModel:
    reference: ModelReference
    bundle: PDModelBundle

    def prepare(self,application):
        missing=[f.name for f in self.bundle.feature_specs if application.get(f.name) is None]
        if missing:raise ValueError("Model application-time evidence is missing: "+", ".join(missing))
        # The bundle owns its fitted imputer/encoder/scaler. No legacy 25-feature transform.
        return prepare_features(pd.DataFrame([application]),self.bundle.feature_specs)

    def predict(self,frame):
        values=np.asarray(self.bundle.predict_default_probability(frame),dtype=float)
        if values.shape!=(1,) or not np.isfinite(values).all() or not 0<=values[0]<=1:
            raise ValueError("Invalid calibrated default probability")
        return float(values[0])


def load_serving_model(application,*,data_mode="LIVE"):
    from utils.db_utils import SessionLocal
    from utils.review_models import PDDeployment
    with SessionLocal() as db:
        row=db.query(PDDeployment).filter_by(tenant_id=application["_tenant_id"],product=application["loan_type"]).first()
        if not row:raise ValueError("No calibrated PD release is active for this tenant/product")
        release,checksum,bundle=read_release(row.release_id,expected_checksum=row.release_sha256,data_mode=data_mode)
        if release.product!=application["loan_type"]:raise ValueError("Active PD release product differs from the application")
        reference=ModelReference(deployment_id=row.id,generation=row.generation,release_id=release.release_id,release_sha256=checksum,
            run_id=release.run_id,product=release.product,data_mode=release.data_mode,model_name=release.model_name,
            model_version="sha256:"+release.artifact_sha256,preprocessing_version=release.preprocessing_version,
            pd_threshold=release.pd_threshold,outcome_definition=release.outcome_definition,
            calibration_method=release.calibration_method,calibration_rows=release.calibration_rows,valid_until=release.valid_until)
        return ServingModel(reference,bundle)


def fence_model(db,tenant,reference,*,data_mode="LIVE",expected_evidence=None):
    from utils.review_models import PDDeployment
    if reference is None:raise ValueError("Re-evaluate under the calibrated PD model before approval")
    changed=db.query(PDDeployment).filter_by(id=reference.deployment_id,tenant_id=tenant,product=reference.product,
        generation=reference.generation,release_id=reference.release_id,release_sha256=reference.release_sha256).update(
            {"generation":PDDeployment.generation},synchronize_session=False)
    if changed!=1:raise ValueError("Active PD release changed; re-evaluate")
    release,checksum,bundle=read_release(reference.release_id,expected_checksum=reference.release_sha256,data_mode=data_mode)
    if release.pd_threshold!=reference.pd_threshold:raise ValueError("PD threshold changed; re-evaluate")
    if (reference.model_version!="sha256:"+release.artifact_sha256 or reference.preprocessing_version!=release.preprocessing_version
        or reference.outcome_definition!=release.outcome_definition or reference.calibration_method!=release.calibration_method
        or reference.calibration_rows!=release.calibration_rows or reference.valid_until!=release.valid_until):
        raise ValueError("Recorded PD provenance differs from the approved release")
    from api.routes.models import validate_pd_policy
    validate_pd_policy(release,checksum,expected_evidence)


def guard_response(db,tenant,application,response):
    if response.decision_record.score_semantics!="DEFAULT_PROBABILITY" or response.decision_record.default_probability is None:return response
    try:fence_model(db,tenant,response.decision_record.model_reference,data_mode=response.decision_record.data_mode,
                    expected_evidence=response.decision_record.pd_policy_evidence)
    except (ValueError,KeyError,TypeError,OSError):
        from agents.decision_engine import DecisionCheck,finalize_decision,project_record
        from api.routes.evaluate import _normalize_to_schema
        from api.schemas import FinalDecisionResponse
        prior=response.decision_record
        fields=prior.model_dump(exclude={"decision","reason_codes","reasons","checks","loan_eligible","non_default_probability"})
        fields["decision_source"]="AUTOMATED";fields["human_review"]=None
        identifier=fields.pop("application_id")
        checks=[c for c in prior.checks if c.name!="model_deployment"]
        checks.append(DecisionCheck(name="model_deployment",status="FAILED",code="PD_DEPLOYMENT_CHANGED",
            message="The active default-risk model or validation evidence changed; re-evaluate under the current release."))
        record=finalize_decision(identifier,checks,**fields)
        return FinalDecisionResponse(**_normalize_to_schema(project_record(record,risk=response.risk_assessment.model_dump(),
            compliance=response.compliance_result.model_dump()),identifier))
    return response
