import httpx
import pytest
import respx

from app.domain.models import (
    CacheStatus,
    Category,
    FileChangeType,
    LineSide,
    ModelTier,
    PublicationStatus,
    ReviewFinding,
    ReviewStatus,
    RiskAssessment,
    RiskLevel,
    RoutingDecision,
    Severity,
)
from app.integrations.github.client import (
    GitHubAPIError,
    GitHubRateLimitError,
    HttpGitHubClient,
    MockGitHubClient,
)
from app.integrations.github.publisher import (
    build_correlation_marker,
    publish_review_safely,
)
from app.reviewer.cost import CostBreakdown
from app.reviewer.orchestrator import ReviewExecutionResult
from app.reviewer.validator import UnanchoredFinding


def _sample_result(
    *,
    with_valid: bool = True,
    with_unanchored: bool = True,
    review_status: ReviewStatus = ReviewStatus.COMPLETED,
) -> ReviewExecutionResult:
    valid = (
        [
            ReviewFinding(
                file_path="src/calc.py",
                start_line=10,
                end_line=10,
                line_side=LineSide.RIGHT,
                severity=Severity.HIGH,
                category=Category.RUNTIME,
                title="Division by zero",
                description="Divisor can be zero.",
                suggested_fix="Check b != 0.",
            )
        ]
        if with_valid
        else []
    )
    unanchored = (
        [
            UnanchoredFinding(
                finding=ReviewFinding(
                    file_path="src/auth.py",
                    start_line=20,
                    end_line=21,
                    line_side=LineSide.LEFT,
                    severity=Severity.CRITICAL,
                    category=Category.SECURITY,
                    title="Removed admin guard",
                    description="Deleted permission check.",
                ),
                unanchored_reason="DELETED_CODE",
                reason="References deleted code.",
            )
        ]
        if with_unanchored
        else []
    )
    return ReviewExecutionResult(
        review_status=review_status,
        summary="Reviewed PR changes.",
        valid_findings=valid,
        unanchored_findings=unanchored,
        routing_decision=RoutingDecision(
            tier=ModelTier.LARGE,
            model_id="openai/gpt-oss-120b",
            route_reason="high_risk_path",
            policy_version="routing-v1",
            risk_assessment=RiskAssessment(
                risk_level=RiskLevel.HIGH,
                signals=["high_risk_path:auth"],
                explanation="auth path",
                policy_version="routing-v1",
            ),
        ),
        cache_status=CacheStatus.MISS,
        provider="mock",
        requested_model="openai/gpt-oss-120b",
        actual_model="openai/gpt-oss-120b",
        cost=CostBreakdown(
            actual_cost_usd=0.0,
            estimated_equivalent_cost_usd=None,
            pricing_version="pricing-v1",
            currency="USD",
            is_estimate_complete=False,
        ),
    )


@respx.mock
async def test_http_github_client_fetches_paginated_pr_diff() -> None:
    respx.get("https://api.github.com/repos/org/repo/pulls/5").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 5,
                "title": "Add helper",
                "body": "PR body",
                "base": {"sha": "base111"},
                "head": {"sha": "head222"},
            },
        )
    )
    respx.get("https://api.github.com/repos/org/repo/pulls/5/files").mock(
        side_effect=[
            httpx.Response(
                200,
                headers={
                    "Link": (
                        '<https://api.github.com/repos/org/repo/pulls/5/files?page=2>; rel="next"'
                    )
                },
                json=[
                    {
                        "filename": "src/a.py",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 1,
                        "patch": "@@ -10,2 +10,2 @@\n-x = 1\n+x = 2\n return x",
                    }
                ],
            ),
            httpx.Response(
                200,
                json=[
                    {
                        "filename": "src/deleted.py",
                        "status": "removed",
                        "additions": 0,
                        "deletions": 1,
                        "patch": "@@ -3,1 +0,0 @@\n-old_fn()",
                    }
                ],
            ),
        ]
    )

    client = HttpGitHubClient(token="ghp_test_token")
    pr_diff = await client.fetch_pull_request_diff(repository="org/repo", pr_number=5)

    assert pr_diff.pr_number == 5
    assert pr_diff.base_sha == "base111"
    assert pr_diff.head_sha == "head222"
    assert pr_diff.files_changed == 2
    assert pr_diff.files[0].changed_lines == {10}
    assert pr_diff.files[0].hunk_lines == {10, 11}
    assert pr_diff.files[0].deleted_lines == {10}
    assert pr_diff.files[1].change_type == FileChangeType.DELETED
    assert pr_diff.files[1].deleted_lines == {3}


@respx.mock
async def test_http_github_client_raises_rate_limit_error_on_429() -> None:
    respx.get("https://api.github.com/repos/org/repo/pulls/5").mock(
        return_value=httpx.Response(
            429,
            headers={"Retry-After": "30"},
            json={"message": "API rate limit exceeded"},
        )
    )
    client = HttpGitHubClient(token="ghp_test_token")
    with pytest.raises(GitHubRateLimitError) as exc_info:
        await client.fetch_pull_request_diff(repository="org/repo", pr_number=5)
    assert exc_info.value.retry_after_seconds == 30.0


async def test_publish_review_dry_run_formats_summary_and_inline_without_posting() -> None:
    client = MockGitHubClient()
    res = _sample_result(with_valid=True, with_unanchored=True)

    pub = await publish_review_safely(
        client,
        repository="org/repo",
        pr_number=5,
        head_sha="head222",
        result=res,
        dry_run=True,
    )
    assert pub.publication_status == PublicationStatus.NOT_APPLICABLE
    assert pub.inline_comments_count == 1
    assert pub.unanchored_count == 1
    assert "Removed admin guard" in pub.body
    assert build_correlation_marker("head222") in pub.body
    assert len(client.submitted_reviews) == 0


async def test_publish_review_posts_only_valid_inline_and_puts_unanchored_in_body() -> None:
    client = MockGitHubClient()
    res = _sample_result(with_valid=True, with_unanchored=True)

    pub = await publish_review_safely(
        client,
        repository="org/repo",
        pr_number=5,
        head_sha="head222",
        result=res,
        dry_run=False,
    )
    assert pub.publication_status == PublicationStatus.PUBLISHED
    assert len(client.submitted_reviews) == 1
    posted = client.submitted_reviews[0]
    assert len(posted["comments"]) == 1
    assert posted["comments"][0]["path"] == "src/calc.py"
    assert posted["comments"][0]["side"] == "RIGHT"
    assert "Removed admin guard" in posted["body"]


async def test_publish_review_reconciles_after_timeout_without_duplicate_comment() -> None:
    client = MockGitHubClient(timeout_after_accepting=True)
    res = _sample_result(with_valid=True, with_unanchored=False)

    pub = await publish_review_safely(
        client,
        repository="org/repo",
        pr_number=5,
        head_sha="head222",
        result=res,
        dry_run=False,
    )
    assert pub.publication_status == PublicationStatus.RECONCILED
    assert len(client.submitted_reviews) == 1

    # Second retry sees existing review and reconciles without posting again
    pub2 = await publish_review_safely(
        client,
        repository="org/repo",
        pr_number=5,
        head_sha="head222",
        result=res,
        dry_run=False,
    )
    assert pub2.publication_status == PublicationStatus.RECONCILED
    assert len(client.submitted_reviews) == 1


async def test_publish_review_returns_failed_when_post_errors_and_not_found_remotely() -> None:
    client = MockGitHubClient(raise_error=GitHubAPIError("502 Bad Gateway"))
    res = _sample_result(with_valid=True, with_unanchored=False)

    pub = await publish_review_safely(
        client,
        repository="org/repo",
        pr_number=5,
        head_sha="head222",
        result=res,
        dry_run=False,
    )
    assert pub.publication_status == PublicationStatus.FAILED
