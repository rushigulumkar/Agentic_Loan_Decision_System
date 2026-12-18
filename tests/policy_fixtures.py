"""Clearly synthetic reviewed evidence used only by offline tests."""
from datetime import date, datetime, timezone
from rules.policy_evidence import Citation, Binding, Snapshot, PolicyContext, retrieve, digest


def guidelines(rule_values=None):
    values = rule_values or {"BUREAU_MIN": 720, "FOIR_MAX": 0.5,
        "AML_PEP_POLICY": {"pep_requires": "decline", "action_if_unresolved": "decline"}}
    citation = Citation(evidence_id="fixture-1", document_id="fixture-policy", version="1",
        source_type="LENDER_POLICY", issuer="TEST LENDER", title="Synthetic test policy",
        source_uri="urn:test:policy", document_sha256="a"*64, locator="section 1",
        quote="Synthetic policy fixture, not an RBI regulation.", effective_from=date(2000,1,1),
        products=("personal",), jurisdiction="IN", lender_types=("NBFC",), lender_id="test-lender",
        review_status="APPROVED", published_on=date(2000,1,1), reviewed_by="test-reviewer", reviewed_on=date(2000,1,1))
    bindings=tuple(Binding(binding_id=name, rule=name, product="personal", source_type="LENDER_POLICY",
        value_sha256=digest(value), evidence_ids=(citation.evidence_id,), review_status="APPROVED",
        reviewed_by="test-reviewer", reviewed_on=date(2000,1,1)) for name,value in values.items())
    snapshot=Snapshot(citations=(citation,),bindings=bindings)
    # Match the engine's UTC policy date even after local midnight in India.
    result=retrieve(snapshot,digest(snapshot.model_dump(mode="json")),PolicyContext(as_of=datetime.now(timezone.utc).date(),
        product="personal",jurisdiction="IN",lender_type="NBFC",lender_id="test-lender"),values)
    return {"retrieval_status":"complete", "feature_guidelines":{"fixture-1":{"summary":citation.quote}},
            "evidence_result": result.model_dump(mode="json")}
