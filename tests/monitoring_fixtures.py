"""Isolate earlier feature tests from the independent monitoring service boundary."""
from monitoring.contracts import MonitorAssessment
from rules.policy_evidence import EvidenceResult
from tests.policy_fixtures import guidelines


def mock_monitoring(monkeypatch,workflow,evidence=None):
    evidence=evidence or EvidenceResult.model_validate(guidelines()["evidence_result"])
    monkeypatch.setattr(workflow,"assess_monitoring",lambda *a,**k:MonitorAssessment(status="PASS",score_semantics="DEFAULT_PROBABILITY",
        deployment_id="fixture-monitoring",generation=1,baseline_id="fixture-baseline",baseline_sha256="b"*64,
        policy_version="fixture-monitoring-1",policy_evidence=evidence,coverage="WARMING_UP"))
    from monitoring import service
    monkeypatch.setattr(service,"guard_response",lambda db,tenant,data,response:response)
    monkeypatch.setattr(service,"fence_assessment",lambda *a,**k:None)
