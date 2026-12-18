"""Package a completed validation run for explicit, tenant-scoped PD activation."""
import argparse
import json
import uuid
from datetime import datetime,timedelta,timezone
from pathlib import Path
import joblib
from pipeline.model_bundle import PDModelBundle
from pipeline.real_data import TrainingConfig
from serving.contracts import PDRelease
from serving.service import registry_root,sha
from rules.policy_evidence import digest


def build_release(run_path,*,reviewed_by,evidence_ref,justification,valid_until=None,root=None):
    run=Path(run_path).resolve();manifest_blob=(run/"run_manifest.json").read_bytes();report_blob=(run/"final_test_report.json").read_bytes()
    if sha(manifest_blob)!=(run/"run_manifest.sha256").read_text().strip() or sha(report_blob)!=(run/"final_test_report.sha256").read_text().strip():
        raise ValueError("Training/validation manifest integrity failed")
    manifest=json.loads(manifest_blob);report=json.loads(report_blob)
    config=TrainingConfig.model_validate(manifest["config"])
    if (manifest["status"]!="TRAINED_SELECTION_LOCKED" or report["status"]!="FINAL_TEST_EVALUATED"
        or report["run_id"]!=manifest["run_id"] or report["selected_model"]!=manifest["selected_model"]
        or not report["selection_locked_before_test"] or not report["test_policy_meets_point_estimate_constraints"]
        or manifest["policy_status"]!="FEASIBLE" or manifest["selected_pd_threshold"] is None
        or (run/"final_test_failure.json").exists()):
        raise ValueError("A successful locked, out-of-time validation and feasible PD threshold are required")
    if sha((run/"pipeline_source.zip").read_bytes())!=manifest["source_archive_sha256"]:
        raise ValueError("Training source archive changed")
    if sha((run/"development_report.json").read_bytes())!=manifest["development_report_sha256"]:
        raise ValueError("Development report changed")
    selected=manifest["artifacts"][manifest["selected_model"]]
    filename=selected["file"]
    if Path(filename).name!=filename:raise ValueError("Unsafe model artifact filename")
    blob=(run/filename).read_bytes()
    if sha(blob)!=selected["sha256"]:raise ValueError("Selected model checksum mismatch")
    # Only trusted locally trained registry artifacts may be deserialized.
    bundle=joblib.load(run/filename)
    if not isinstance(bundle,PDModelBundle):raise ValueError("Expected a calibrated default-risk bundle")
    if bundle.run_id!=manifest["run_id"] or bundle.pd_threshold!=manifest["selected_pd_threshold"]:
        raise ValueError("Selected model does not match the locked run")
    now=datetime.now(timezone.utc)
    release=PDRelease(release_id="pd-"+manifest["run_id"]+"-"+sha(blob)[:12]+"-"+uuid.uuid4().hex[:8],run_id=manifest["run_id"],product=config.product,
        data_mode="LIVE" if config.source_type=="real" else "SYNTHETIC_DEMO",model_name=bundle.model_name,
        artifact_sha256=sha(blob),preprocessing_version="sha256:"+digest({"bundle_sha256":sha(blob),"features":[f.model_dump(mode="json") for f in bundle.feature_specs]}),
        pd_threshold=bundle.pd_threshold,outcome_definition=bundle.outcome_definition,
        calibration_method=bundle.calibrator.method,calibration_rows=bundle.calibrator.fitted_rows_,
        feature_specs=tuple(f.model_dump(mode="json") for f in bundle.feature_specs),source_data_sha256=manifest["data_sha256"],
        run_manifest_sha256=sha(manifest_blob),final_report_sha256=sha(report_blob),reviewed_by=reviewed_by,
        evidence_ref=evidence_ref,justification=justification,created_at=now,valid_until=valid_until or now+timedelta(days=30))
    directory=(Path(root) if root else registry_root())/release.release_id
    directory.mkdir(parents=True,exist_ok=False)
    for name,content in (("model.joblib",blob),("run_manifest.json",manifest_blob),("final_test_report.json",report_blob)):
        (directory/name).write_bytes(content)
    envelope={"release":release.model_dump(mode="json"),"sha256":digest(release.model_dump(mode="json"))}
    (directory/"release.json").write_text(json.dumps(envelope,indent=2,allow_nan=False),encoding="utf-8")
    return release,envelope["sha256"]


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("run","reviewed-by","evidence-ref","justification"):parser.add_argument("--"+name,required=True)
    args=parser.parse_args(argv)
    release,checksum=build_release(args.run,reviewed_by=args.reviewed_by,evidence_ref=args.evidence_ref,justification=args.justification)
    print(json.dumps({"release_id":release.release_id,"sha256":checksum,"data_mode":release.data_mode,"pd_threshold":release.pd_threshold,
        "status":"PACKAGED_NOT_ACTIVATED"}))


if __name__=="__main__":main()
