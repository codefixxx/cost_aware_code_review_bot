import pytest
from pydantic import ValidationError

from app.domain.models import (
    Category,
    ChangedFile,
    FileChangeType,
    LLMResponse,
    ModelTier,
    PullRequestDiff,
    ReviewEnvelope,
    ReviewFinding,
    ReviewStatus,
    RiskAssessment,
    RiskLevel,
    RoutingDecision,
    Severity,
    TokenUsage,
)


def _valid_finding(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "file_path": "src/app.py",
        "start_line": 10,
        "end_line": 12,
        "severity": "HIGH",
        "category": "LOGIC",
        "title": "Off-by-one loop bound",
        "description": "The loop stops before processing the last element.",
        "suggested_fix": "Use <= instead of < on line 10.",
        "confidence": 0.85,
    }
    base.update(overrides)
    return base


def test_valid_review_finding_and_envelope_parse_cleanly() -> None:
    envelope = ReviewEnvelope.model_validate(
        {
            "summary": "Found one logic defect in src/app.py.",
            "findings": [_valid_finding()],
            "review_status": "COMPLETED",
        }
    )
    assert envelope.review_status == ReviewStatus.COMPLETED
    assert len(envelope.findings) == 1
    finding = envelope.findings[0]
    assert finding.severity == Severity.HIGH
    assert finding.category == Category.LOGIC
    assert finding.start_line == 10
    assert finding.end_line == 12


@pytest.mark.parametrize("bad_severity", ["BLOCKER", "WARN", "high", ""])
def test_finding_rejects_unsupported_severity(bad_severity: str) -> None:
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate(_valid_finding(severity=bad_severity))


@pytest.mark.parametrize("bad_category", ["STYLE", "TYPO", "logic", ""])
def test_finding_rejects_unsupported_category(bad_category: str) -> None:
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate(_valid_finding(category=bad_category))


def test_finding_rejects_non_positive_or_inverted_line_range() -> None:
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate(_valid_finding(start_line=0, end_line=1))
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate(_valid_finding(start_line=15, end_line=10))


@pytest.mark.parametrize("bad_confidence", [-0.1, 1.1])
def test_finding_rejects_out_of_range_confidence(bad_confidence: float) -> None:
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate(_valid_finding(confidence=bad_confidence))


def test_finding_rejects_oversized_title_or_description() -> None:
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate(_valid_finding(title="x" * 201))
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate(_valid_finding(description="x" * 4001))


def test_envelope_rejects_no_issues_with_non_empty_findings() -> None:
    with pytest.raises(ValidationError, match="NO_ISSUES"):
        ReviewEnvelope.model_validate(
            {
                "summary": "Looks good.",
                "findings": [_valid_finding()],
                "review_status": "NO_ISSUES",
            }
        )


def test_envelope_rejects_too_many_findings() -> None:
    many = [_valid_finding(start_line=i + 1, end_line=i + 1) for i in range(51)]
    with pytest.raises(ValidationError):
        ReviewEnvelope.model_validate(
            {
                "summary": "Too many findings.",
                "findings": many,
                "review_status": "COMPLETED",
            }
        )


def test_pull_request_diff_and_routing_decision_models() -> None:
    changed = ChangedFile(
        path="src/auth/login.py",
        change_type=FileChangeType.MODIFIED,
        additions=5,
        deletions=2,
        patch="@@ -1,2 +1,5 @@\n+pass",
        changed_lines={1, 2, 3},
        content_hash="abc123",
    )
    pr_diff = PullRequestDiff(
        repository="codefixxx/cost_aware_code_review_bot",
        pr_number=42,
        base_sha="base123",
        head_sha="head456",
        files=[changed],
        additions=5,
        deletions=2,
        files_changed=1,
    )
    risk = RiskAssessment(
        risk_level=RiskLevel.HIGH,
        signals=["high_risk_path:auth"],
        explanation="File matches auth pattern.",
        policy_version="routing-v1",
    )
    decision = RoutingDecision(
        tier=ModelTier.LARGE,
        model_id="openai/gpt-oss-120b",
        route_reason="high_risk_path",
        policy_version="routing-v1",
        risk_assessment=risk,
    )
    assert pr_diff.files[0].changed_lines == {1, 2, 3}
    assert decision.tier == ModelTier.LARGE
    assert decision.risk_assessment.risk_level == RiskLevel.HIGH


def test_llm_response_allows_unknown_usage_and_cost_as_none() -> None:
    resp = LLMResponse(
        content='{"summary": "ok", "findings": [], "review_status": "NO_ISSUES"}',
        provider="groq",
        requested_model="openai/gpt-oss-20b",
        actual_model="openai/gpt-oss-20b",
        usage=TokenUsage(),
        provider_cost_usd=None,
        request_id="req_123",
        finish_reason="stop",
        latency_ms=250,
    )
    assert resp.usage.input_tokens is None
    assert resp.usage.output_tokens is None
    assert resp.provider_cost_usd is None
