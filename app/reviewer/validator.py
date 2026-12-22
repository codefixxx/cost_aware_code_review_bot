import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.domain.models import PullRequestDiff, ReviewEnvelope, ReviewFinding, ReviewStatus

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL)


class InvalidReviewOutputError(Exception):
    """Raised when LLM output is malformed JSON or fails Pydantic schema validation."""


class RejectedFinding(BaseModel):
    """A finding rejected by path or diff-line validation (never published)."""

    finding: ReviewFinding
    validation_status: Literal["INVALID_PATH", "INVALID_LINE"]
    reason: str


class ValidatedReviewResult(BaseModel):
    """Result of schema, PR-path, and changed-line validation."""

    summary: str
    review_status: ReviewStatus
    valid_findings: list[ReviewFinding] = Field(default_factory=list)
    rejected_findings: list[RejectedFinding] = Field(default_factory=list)


def _strip_json_fences(raw_content: str) -> str:
    stripped = raw_content.strip()
    match = _FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _normalize_path(path: str) -> str:
    normalized = path.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def validate_llm_review_output(
    raw_content: str,
    pr_diff: PullRequestDiff,
) -> ValidatedReviewResult:
    """Parse and validate untrusted LLM output against schema, PR paths, and changed lines."""
    cleaned = _strip_json_fences(raw_content)
    try:
        parsed_json = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise InvalidReviewOutputError(f"Malformed JSON in LLM output: {exc}") from exc

    try:
        envelope = ReviewEnvelope.model_validate(parsed_json)
    except ValidationError as exc:
        raise InvalidReviewOutputError(
            f"LLM output failed ReviewEnvelope schema validation: {exc}"
        ) from exc

    file_allowed_lines = {
        _normalize_path(f.path): (f.hunk_lines or f.changed_lines)
        for f in pr_diff.files
        if f.skip_reason is None
    }

    valid_findings: list[ReviewFinding] = []
    rejected_findings: list[RejectedFinding] = []

    for finding in envelope.findings:
        norm_path = _normalize_path(finding.file_path)
        if norm_path not in file_allowed_lines:
            rejected_findings.append(
                RejectedFinding(
                    finding=finding,
                    validation_status="INVALID_PATH",
                    reason=f"File '{finding.file_path}' is not an eligible changed file in PR.",
                )
            )
            continue

        allowed_lines = file_allowed_lines[norm_path]
        overlaps = any(
            line in allowed_lines for line in range(finding.start_line, finding.end_line + 1)
        )
        if not overlaps:
            rejected_findings.append(
                RejectedFinding(
                    finding=finding,
                    validation_status="INVALID_LINE",
                    reason=(
                        f"Lines {finding.start_line}-{finding.end_line} do not overlap "
                        f"diff hunk lines in '{norm_path}'."
                    ),
                )
            )
            continue

        normalized_finding = finding.model_copy(update={"file_path": norm_path})
        valid_findings.append(normalized_finding)

    return ValidatedReviewResult(
        summary=envelope.summary,
        review_status=envelope.review_status,
        valid_findings=valid_findings,
        rejected_findings=rejected_findings,
    )
