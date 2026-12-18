import json
from datetime import date
import pytest
from pydantic import ValidationError
from rules.policy_evidence import Citation, Snapshot, EvidenceResult, load_snapshot, retrieve, validate_result, digest
from tests.policy_fixtures import guidelines
from pipeline.ingest_rag import build_snapshot


def fixture():
    result=EvidenceResult.model_validate(guidelines()["evidence_result"])
    return Snapshot(citations=result.citations, bindings=result.bindings),result.context


def test_exact_document_quote_and_hash_are_preserved(tmp_path):
    snapshot,context=fixture()
    citation=snapshot.citations[0].model_dump(mode="json")
    source=tmp_path/"policy.txt"
    source.write_text(citation["quote"],encoding="utf-8")
    citation.pop("document_sha256")
    citation["document_path"]="policy.txt"
    manifest=tmp_path/"manifest.json"
    manifest.write_text(json.dumps({"citations":[citation],"bindings":[b.model_dump(mode="json") for b in snapshot.bindings]}))
    output=tmp_path/"snapshot.json"
    result=build_snapshot(manifest,output)
    loaded,checksum=load_snapshot(output)
    assert checksum==result["snapshot_sha256"]
    assert loaded.citations[0].quote==citation["quote"]
    with pytest.raises(FileExistsError):build_snapshot(manifest,output)
    result["snapshot"]["citations"][0]["quote"]="tampered"
    output.write_text(json.dumps(result))
    with pytest.raises(ValueError,match="checksum"):load_snapshot(output)


@pytest.mark.parametrize("change", [
    {"effective_from":date(2099,1,1)}, {"effective_to":date(2020,1,1)},
    {"products":("housing",)}, {"jurisdiction":"OTHER"}, {"lender_types":("BANK",)},
    {"lender_id":"another-lender"}, {"review_status":"DRAFT"}, {"review_status":"RETIRED"},
    {"reviewed_on":date(2099,1,1)}, {"published_on":date(2099,1,1)}])
def test_inapplicable_evidence_cannot_support_a_rule(change):
    snapshot,context=fixture()
    altered= snapshot.citations[0].model_copy(update=change)
    snapshot=Snapshot(citations=(altered,),bindings=snapshot.bindings)
    result=retrieve(snapshot,digest(snapshot.model_dump(mode="json")),context,{"BUREAU_MIN":720})
    assert result.unresolved
    with pytest.raises(ValueError):validate_result(result,{"BUREAU_MIN":720})


def test_effective_end_is_exclusive_and_old_snapshot_replays():
    snapshot,context=fixture()
    c=snapshot.citations[0].model_copy(update={"effective_to":date(2025,1,1)})
    old=context.model_copy(update={"as_of":date(2024,12,31)})
    assert c.applies(old)
    assert not c.applies(context.model_copy(update={"as_of":date(2025,1,1)}))


def test_rule_edits_and_conflicting_bindings_require_review():
    snapshot,context=fixture()
    result=retrieve(snapshot,"a"*64,context,{"BUREAU_MIN":721})
    assert result.unresolved
    extra=snapshot.bindings[0].model_copy(update={"binding_id":"conflict"})
    snapshot=Snapshot(citations=snapshot.citations,bindings=(*snapshot.bindings,extra))
    result=retrieve(snapshot,"a"*64,context,{snapshot.bindings[0].rule:720})
    assert result.unresolved


def test_lender_evidence_cannot_be_relabelled_rbi():
    snapshot,context=fixture()
    raw=snapshot.citations[0].model_dump(mode="json")
    raw.update(source_type="RBI_REGULATION",issuer="RBI",source_uri="https://example.com/rbi",lender_id=None)
    with pytest.raises(ValidationError):Citation.model_validate(raw)
    b=snapshot.bindings[0].model_copy(update={"source_type":"RBI_REGULATION"})
    result=retrieve(Snapshot(citations=snapshot.citations,bindings=(b,)),"a"*64,context,{b.rule:720})
    assert result.unresolved


def test_overlapping_document_versions_require_explicit_resolution():
    snapshot,context=fixture()
    newer=snapshot.citations[0].model_copy(update={"evidence_id":"newer", "version":"2"})
    result=retrieve(Snapshot(citations=(*snapshot.citations,newer),bindings=snapshot.bindings),"a"*64,context,{"BUREAU_MIN":720})
    assert any("overlapping" in issue for issue in result.unresolved)


def test_unknown_llm_citation_fails_compliance(monkeypatch):
    from agents import compliance_agent
    from rules.rule_engine import evaluate_hard_constraints
    class LLM:
        def invoke(self,prompt):
            return json.dumps({"soft_violations":[{"feature":"income","guideline_reference":"invented",
                "concern":"Concern","severity":"minor","recommendation":"Review"}]})
    monkeypatch.setattr(compliance_agent,"get_llm",LLM)
    app={"loan_type":"personal","bureau_score":780,"foir_total_obligations_pct":20}
    with pytest.raises(compliance_agent.ComplianceCheckUnavailable):
        compliance_agent.evaluate_soft_compliance(app,guidelines(),evaluate_hard_constraints(app,"personal"))


def test_default_legacy_collection_never_counts_as_verified(monkeypatch):
    from agents.rag_agent import retrieve_feature_guidelines
    monkeypatch.delenv("POLICY_SNAPSHOT_PATH",raising=False)
    assert retrieve_feature_guidelines({"loan_type":"personal"})["retrieval_status"]=="unavailable"


def test_valid_rbi_source_is_classified_independently():
    snapshot,context=fixture()
    raw=snapshot.citations[0].model_dump(mode="json")
    raw.update(source_type="RBI_REGULATION",issuer="RBI",source_uri="https://www.rbi.org.in/test-fixture",lender_id=None)
    citation=Citation.model_validate(raw)
    assert citation.source_type=="RBI_REGULATION"
    assert citation.applies(context.model_copy(update={"lender_id":"another-lender"}))


def test_soft_concern_source_type_is_assigned_from_evidence(monkeypatch):
    from agents import compliance_agent
    from rules.rule_engine import evaluate_hard_constraints
    class LLM:
        def invoke(self,prompt):
            return json.dumps({"soft_violations":[{"feature":"income","guideline_reference":"fixture-1",
                "concern":"Review evidence","severity":"minor","recommendation":"Review", "source_type":"RBI_REGULATION"}]})
    monkeypatch.setattr(compliance_agent,"get_llm",LLM)
    app={"loan_type":"personal","bureau_score":780,"foir_total_obligations_pct":20}
    concerns=compliance_agent.evaluate_soft_compliance(app,guidelines(),evaluate_hard_constraints(app,"personal"))
    assert concerns[0].source_type=="LENDER_POLICY"
