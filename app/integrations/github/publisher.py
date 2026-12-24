from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.domain.models import LineSide, PublicationStatus, ReviewFinding, ReviewStatus
from app.integrations.github.client import GitHubAPIError, GitHubClientProtocol
from app.reviewer.orchestrator import ReviewExecutionResult


class PublishResult(BaseModel):
    """Outcome of publishing (or dry-running) a PR review to GitHub."""

    publication_status: PublicationStatus
    review_url: str | None = None
    inline_comments_count: int = 0
    unanchored_count: int = 0
    body: str
    comments: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


def build_correlation_marker(head_sha: str) -> str:
    """Build a hidden HTML marker used to reconcile duplicate review submissions."""
    return f"<!-- cost-aware-review-bot:sha={head_sha} -->"


def format_inline_comments(valid_findings: list[ReviewFinding]) -> list[dict[str, Any]]:
    """Format only validated RIGHT-side findings as GitHub inline review comments."""
    comments: list[dict[str, Any]] = []
    for finding in valid_findings:
        if finding.line_side != LineSide.RIGHT:
            continue

        body_lines = [
            f"**[{finding.severity.value} | {finding.category.value}] {finding.title}**",
            "",
            finding.description,
        ]
        if finding.suggested_fix:
            body_lines.extend(["", f"**Suggested fix:** {finding.suggested_fix}"])

        comment: dict[str, Any] = {
            "path": finding.file_path,
            "line": finding.end_line,
            "side": "RIGHT",
            "body": "\n".join(body_lines),
        }
        if finding.end_line > finding.start_line:
            comment["start_line"] = finding.start_line
            comment["start_side"] = "RIGHT"
        comments.append(comment)
    return comments


def format_review_body(result: ReviewExecutionResult, *, head_sha: str) -> str:
    """Format top-level PR review body, including UNANCHORED deletion findings."""
    lines = [
        "### Cost-Aware Code Review",
        f"- **Model:** `{result.actual_model or result.requested_model}` "
        f"(`{result.routing_decision.tier.value}`, "
        f"reason: `{result.routing_decision.route_reason}`)",
        f"- **Status:** `{result.review_status.value}` | **Cache:** `{result.cache_status.value}`",
        "",
        result.summary,
    ]

    if result.skipped_files:
        lines.extend(["", "#### Skipped / Omitted Files"])
        for path, reason in sorted(result.skipped_files.items()):
            lines.append(f"- `{path}`: `{reason}`")

    if result.unanchored_findings:
        lines.extend(["", "#### Findings on Deleted Code (Summary Only)"])
        for item in result.unanchored_findings:
            f = item.finding
            lines.append(
                f"- **[{f.severity.value} | {f.category.value}] {f.title}** "
                f"(`{f.file_path}` old lines {f.start_line}-{f.end_line}, "
                f"`{item.unanchored_reason}`): {f.description}"
            )

    lines.extend(["", build_correlation_marker(head_sha)])
    return "\n".join(lines)


async def _find_existing_review_url(
    client: GitHubClientProtocol,
    *,
    repository: str,
    pr_number: int,
    marker: str,
) -> str | None:
    reviews = await client.list_pull_request_reviews(repository=repository, pr_number=pr_number)
    for review in reviews:
        body = review.get("body")
        if isinstance(body, str) and marker in body:
            url = review.get("html_url")
            return str(url) if url else ""
    return None


async def publish_review_safely(
    client: GitHubClientProtocol,
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
    result: ReviewExecutionResult,
    dry_run: bool = False,
) -> PublishResult:
    """Publish validated findings to GitHub with pre-check and timeout reconciliation."""
    body = format_review_body(result, head_sha=head_sha)
    comments = format_inline_comments(result.valid_findings)
    marker = build_correlation_marker(head_sha)

    if dry_run or result.review_status == ReviewStatus.FAILED:
        return PublishResult(
            publication_status=PublicationStatus.NOT_APPLICABLE,
            inline_comments_count=len(comments),
            unanchored_count=len(result.unanchored_findings),
            body=body,
            comments=comments,
        )

    existing_url = await _find_existing_review_url(
        client, repository=repository, pr_number=pr_number, marker=marker
    )
    if existing_url is not None:
        return PublishResult(
            publication_status=PublicationStatus.RECONCILED,
            review_url=existing_url or None,
            inline_comments_count=len(comments),
            unanchored_count=len(result.unanchored_findings),
            body=body,
            comments=comments,
        )

    try:
        posted = await client.submit_pull_request_review(
            repository=repository,
            pr_number=pr_number,
            commit_sha=head_sha,
            body=body,
            comments=comments,
        )
        url = posted.get("html_url")
        return PublishResult(
            publication_status=PublicationStatus.PUBLISHED,
            review_url=str(url) if url else None,
            inline_comments_count=len(comments),
            unanchored_count=len(result.unanchored_findings),
            body=body,
            comments=comments,
        )
    except (httpx.TimeoutException, GitHubAPIError) as exc:
        try:
            reconciled_url = await _find_existing_review_url(
                client, repository=repository, pr_number=pr_number, marker=marker
            )
            if reconciled_url is not None:
                return PublishResult(
                    publication_status=PublicationStatus.RECONCILED,
                    review_url=reconciled_url or None,
                    inline_comments_count=len(comments),
                    unanchored_count=len(result.unanchored_findings),
                    body=body,
                    comments=comments,
                )
        except (httpx.HTTPError, GitHubAPIError):
            pass

        return PublishResult(
            publication_status=PublicationStatus.FAILED,
            inline_comments_count=len(comments),
            unanchored_count=len(result.unanchored_findings),
            body=body,
            comments=comments,
            error=str(exc),
        )
