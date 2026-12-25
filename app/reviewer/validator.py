import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from app.domain.models import (
    FileChangeType,
    FindingStatus,
    LineSide,
    PullRequestDiff,
    ReviewEnvelope,
    ReviewFinding,
    ReviewStatus,
)

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL)


class InvalidReviewOutputError(Exception):
    """Raised when LLM output is malformed JSON or fails Pydantic schema validation."""


class UnanchoredFinding(BaseModel):
    """A legitimate finding (e.g. on deleted code) that cannot be anchored inline."""

    finding: ReviewFinding
    status: FindingStatus = FindingStatus.UNANCHORED
    unanchored_reason: Literal["DELETED_FILE", "DELETED_CODE"]
    reason: str


class RejectedFinding(BaseModel):
    """A finding rejected by path, diff-line, or confidence validation (never published)."""

    finding: ReviewFinding
    status: FindingStatus = FindingStatus.REJECTED
    validation_status: Literal["INVALID_PATH", "INVALID_LINE", "LOW_CONFIDENCE"]
    reason: str


class ValidatedReviewResult(BaseModel):
    """Result of schema, PR-path, and diff-hunk validation."""

    summary: str
    review_status: ReviewStatus
    valid_findings: list[ReviewFinding] = Field(default_factory=list)
    unanchored_findings: list[UnanchoredFinding] = Field(default_factory=list)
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


_CATEGORY_ALIASES: dict[str, str] = {
    "COMPILATION": "LOGIC",
    "SYNTAX": "LOGIC",
    "TYPE": "LOGIC",
    "TYPES": "LOGIC",
    "CORRECTNESS": "LOGIC",
    "BUG": "LOGIC",
    "CONCURRENCY": "RUNTIME",
    "ERROR_HANDLING": "RUNTIME",
    "CRASH": "RUNTIME",
    "EXCEPTION": "RUNTIME",
    "VULNERABILITY": "SECURITY",
    "AUTH": "SECURITY",
    "EFFICIENCY": "PERFORMANCE",
    "LATENCY": "PERFORMANCE",
    "MEMORY": "PERFORMANCE",
    "RESILIENCE": "RELIABILITY",
    "AVAILABILITY": "RELIABILITY",
    "MAINTAINABILITY": "RELIABILITY",
    "STYLE": "RELIABILITY",
}


def _normalize_envelope_payload(parsed_json: Any) -> Any:
    """Normalize common LLM enum casing and near-miss category aliases before Pydantic."""
    if not isinstance(parsed_json, dict):
        return parsed_json
    findings = parsed_json.get("findings")
    if not isinstance(findings, list):
        return parsed_json

    normalized_findings: list[Any] = []
    for item in findings:
        if not isinstance(item, dict):
            normalized_findings.append(item)
            continue
        updated = dict(item)
        raw_cat = updated.get("category")
        if isinstance(raw_cat, str):
            upper_cat = raw_cat.strip().upper().replace("-", "_").replace(" ", "_")
            updated["category"] = _CATEGORY_ALIASES.get(upper_cat, upper_cat)
        for field_name in ("severity", "line_side"):
            raw_val = updated.get(field_name)
            if isinstance(raw_val, str):
                updated[field_name] = raw_val.strip().upper()
        normalized_findings.append(updated)

    result = dict(parsed_json)
    result["findings"] = normalized_findings
    return result


def validate_llm_review_output(
    raw_content: str,
    pr_diff: PullRequestDiff,
    *,
    min_confidence: float = 0.70,
) -> ValidatedReviewResult:
    """Parse and validate untrusted LLM output against schema, PR paths, and diff hunks."""
    cleaned = _strip_json_fences(raw_content)
    try:
        parsed_json = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise InvalidReviewOutputError(f"Malformed JSON in LLM output: {exc}") from exc

    normalized_json = _normalize_envelope_payload(parsed_json)
    try:
        envelope = ReviewEnvelope.model_validate(normalized_json)
    except ValidationError as exc:
        raise InvalidReviewOutputError(
            f"LLM output failed ReviewEnvelope schema validation: {exc}"
        ) from exc

    eligible_files = {
        _normalize_path(f.path): f
        for f in pr_diff.files
        if f.skip_reason is None
    }
    deleted_files = {
        _normalize_path(f.path): f
        for f in pr_diff.files
        if f.change_type == FileChangeType.DELETED
    }

    valid_findings: list[ReviewFinding] = []
    unanchored_findings: list[UnanchoredFinding] = []
    rejected_findings: list[RejectedFinding] = []

    for finding in envelope.findings:
        if finding.confidence is not None and finding.confidence < min_confidence:
            rejected_findings.append(
                RejectedFinding(
                    finding=finding,
                    validation_status="LOW_CONFIDENCE",
                    reason=(
                        f"Finding confidence {finding.confidence:.2f} is below "
                        f"minimum threshold {min_confidence:.2f}."
                    ),
                )
            )
            continue

        norm_path = _normalize_path(finding.file_path)
        target_file = eligible_files.get(norm_path) or deleted_files.get(norm_path)
        if target_file is None:
            rejected_findings.append(
                RejectedFinding(
                    finding=finding,
                    validation_status="INVALID_PATH",
                    reason=f"File '{finding.file_path}' is not an eligible changed file in PR.",
                )
            )
            continue

        line_range = range(finding.start_line, finding.end_line + 1)
        unanchored_kind: Literal["DELETED_FILE", "DELETED_CODE"] = (
            "DELETED_FILE"
            if target_file.change_type == FileChangeType.DELETED
            else "DELETED_CODE"
        )

        if finding.line_side == LineSide.LEFT:
            if any(line in target_file.deleted_lines for line in line_range):
                unanchored_findings.append(
                    UnanchoredFinding(
                        finding=finding.model_copy(update={"file_path": norm_path}),
                        unanchored_reason=unanchored_kind,
                        reason=(
                            f"Finding references deleted code (LEFT lines "
                            f"{finding.start_line}-{finding.end_line}) in '{norm_path}' "
                            "which has no new-file inline location; include in PR summary."
                        ),
                    )
                )
            else:
                rejected_findings.append(
                    RejectedFinding(
                        finding=finding,
                        validation_status="INVALID_LINE",
                        reason=(
                            f"LEFT lines {finding.start_line}-{finding.end_line} do not overlap "
                            f"deleted lines in '{norm_path}'."
                        ),
                    )
                )
            continue

        allowed_hunk_lines = (
            (target_file.hunk_lines or target_file.changed_lines)
            if target_file.change_type != FileChangeType.DELETED
            else set()
        )
        if any(line in allowed_hunk_lines for line in line_range):
            valid_findings.append(finding.model_copy(update={"file_path": norm_path}))
            continue

        rejected_findings.append(
            RejectedFinding(
                finding=finding,
                validation_status="INVALID_LINE",
                reason=(
                    f"RIGHT lines {finding.start_line}-{finding.end_line} do not overlap "
                    f"diff hunk lines in '{norm_path}'."
                ),
            )
        )

    return ValidatedReviewResult(
        summary=envelope.summary,
        review_status=envelope.review_status,
        valid_findings=valid_findings,
        unanchored_findings=unanchored_findings,
        rejected_findings=rejected_findings,
    )
