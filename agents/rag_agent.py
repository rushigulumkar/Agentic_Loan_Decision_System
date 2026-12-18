"""Retrieve reviewed, applicable citations from a content-addressed policy snapshot."""
import os
from datetime import datetime, timezone
from rules.policy_evidence import PolicyContext, load_snapshot, retrieve


def retrieve_feature_guidelines(applicant_data, top_k=3, *, rule_values=None, context=None, snapshot_path=None):
    path = snapshot_path or os.getenv("POLICY_SNAPSHOT_PATH")
    if not path:
        return {"retrieval_status": "unavailable", "feature_guidelines": {},
                "reason": "No reviewed policy snapshot is configured"}
    context = context or PolicyContext(as_of=datetime.now(timezone.utc).date(),
        product=applicant_data["loan_type"], jurisdiction=os.getenv("POLICY_JURISDICTION", "IN"),
        lender_type=os.environ["POLICY_LENDER_TYPE"], lender_id=os.environ["POLICY_LENDER_ID"])
    snapshot, checksum = load_snapshot(path)
    result = retrieve(snapshot, checksum, context, rule_values or {}, query=" ".join(applicant_data), top_k=top_k)
    return {"retrieval_status": "complete" if not result.unresolved and result.citations else "incomplete",
        "feature_guidelines": {c.evidence_id: {"summary": c.quote, "source_type": c.source_type,
            "citation": c.model_dump(mode="json")} for c in result.citations},
        "evidence_result": result.model_dump(mode="json")}


def check_rag_health():
    try:
        snapshot, checksum = load_snapshot(os.environ["POLICY_SNAPSHOT_PATH"])
        return {"status": "healthy", "mode": "versioned_snapshot", "snapshot_sha256": checksum,
                "document_count": len(snapshot.citations)}
    except (KeyError, ValueError, OSError):
        return {"status": "unavailable", "mode": "versioned_snapshot", "document_count": 0}
