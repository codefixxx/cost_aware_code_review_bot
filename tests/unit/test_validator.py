import json

import pytest

from app.domain.models import (
    ChangedFile,
    FileChangeType,
    FindingStatus,
    LineSide,
    PullRequestDiff,
    ReviewStatus,
)
from app.reviewer.validator import InvalidReviewOutputError, validate_llm_review_output


def _sample_pr_diff() -> PullRequestDiff:
    return PullRequestDiff(
        repository="org/repo",
        pr_number=10,
        files=[
            ChangedFile(
                path="src/calc.py",
                change_type=FileChangeType.MODIFIED,
                additions=3,
                deletions=1,
                patch="@@ -10,2 +10,4 @@\n+x = 1",
                changed_lines={11, 12, 13},
                hunk_lines={10, 11, 12, 13},
            )
        ],
        additions=3,
        deletions=1,
        files_changed=1,
    )


def test_valid_json_and_fenced_json_pass_validation() -> None:
    payload = {
        "summary": "Found one bug.",
        "findings": [
            {
                "file_path": "src/calc.py",
                "start_line": 12,
                "end_line": 13,
                "severity": "HIGH",
                "category": "LOGIC",
                "title": "Incorrect branch",
                "description": "Division by zero is possible.",
                "suggested_fix": "Check divisor != 0.",
                "confidence": 0.9,
            }
        ],
        "review_status": "COMPLETED",
    }
    fenced = f"```json\n{json.dumps(payload)}\n```"
    result = validate_llm_review_output(fenced, _sample_pr_diff())
    assert result.review_status == ReviewStatus.COMPLETED
    assert len(result.valid_findings) == 1
    assert len(result.rejected_findings) == 0


def test_malformed_json_raises_invalid_review_output_error() -> None:
    with pytest.raises(InvalidReviewOutputError, match="JSON"):
        validate_llm_review_output("{not valid json", _sample_pr_diff())


def test_invalid_enum_in_json_raises_invalid_review_output_error() -> None:
    bad_payload = json.dumps(
        {
            "summary": "Bad enum.",
            "findings": [
                {
                    "file_path": "src/calc.py",
                    "start_line": 11,
                    "end_line": 11,
                    "severity": "MEGA_HIGH",
                    "category": "LOGIC",
                    "title": "Bad",
                    "description": "Bad",
                }
            ],
            "review_status": "COMPLETED",
        }
    )
    with pytest.raises(InvalidReviewOutputError, match="schema"):
        validate_llm_review_output(bad_payload, _sample_pr_diff())


def test_hallucinated_file_path_is_rejected_and_not_in_valid_findings() -> None:
    payload = json.dumps(
        {
            "summary": "Hallucinated file.",
            "findings": [
                {
                    "file_path": "src/nonexistent.py",
                    "start_line": 11,
                    "end_line": 11,
                    "severity": "MEDIUM",
                    "category": "RUNTIME",
                    "title": "Missing file",
                    "description": "This file is not in the PR.",
                }
            ],
            "review_status": "COMPLETED",
        }
    )
    result = validate_llm_review_output(payload, _sample_pr_diff())
    assert len(result.valid_findings) == 0
    assert len(result.rejected_findings) == 1
    assert result.rejected_findings[0].validation_status == "INVALID_PATH"


def test_context_line_inside_hunk_is_accepted_while_outside_hunk_is_rejected() -> None:
    payload = json.dumps(
        {
            "summary": "Context line and out-of-diff line.",
            "findings": [
                {
                    "file_path": "src/calc.py",
                    "start_line": 10,
                    "end_line": 10,
                    "severity": "HIGH",
                    "category": "RUNTIME",
                    "title": "Exposed bug on context line",
                    "description": "Line 10 is a context line inside the diff hunk.",
                },
                {
                    "file_path": "src/calc.py",
                    "start_line": 99,
                    "end_line": 102,
                    "severity": "LOW",
                    "category": "LOGIC",
                    "title": "Unchanged line",
                    "description": "Line 99 is completely outside the diff hunk.",
                },
            ],
            "review_status": "COMPLETED",
        }
    )
    result = validate_llm_review_output(payload, _sample_pr_diff())
    assert len(result.valid_findings) == 1
    assert result.valid_findings[0].start_line == 10
    assert len(result.unanchored_findings) == 0
    assert len(result.rejected_findings) == 1
    assert result.rejected_findings[0].status == FindingStatus.REJECTED
    assert result.rejected_findings[0].validation_status == "INVALID_LINE"


def test_deleted_code_finding_is_preserved_as_unanchored() -> None:
    pr_diff = PullRequestDiff(
        repository="org/repo",
        pr_number=11,
        files=[
            ChangedFile(
                path="src/auth.py",
                change_type=FileChangeType.MODIFIED,
                additions=0,
                deletions=2,
                patch=(
                    "@@ -20,2 +20,0 @@\n"
                    "-    if not user.is_admin:\n"
                    "-        raise PermissionError()"
                ),
                changed_lines=set(),
                hunk_lines=set(),
                deleted_lines={20, 21},
            ),
            ChangedFile(
                path="src/old_guard.py",
                change_type=FileChangeType.DELETED,
                additions=0,
                deletions=1,
                patch="@@ -5,1 +0,0 @@\n-verify_token()",
                changed_lines=set(),
                hunk_lines=set(),
                deleted_lines={5},
                skip_reason="deleted_file",
            ),
        ],
        additions=0,
        deletions=3,
        files_changed=2,
    )
    payload = json.dumps(
        {
            "summary": "Removed authorization checks.",
            "findings": [
                {
                    "file_path": "src/auth.py",
                    "start_line": 20,
                    "end_line": 21,
                    "line_side": "LEFT",
                    "severity": "CRITICAL",
                    "category": "SECURITY",
                    "title": "Admin check removed",
                    "description": "Removing the admin guard exposes endpoint.",
                },
                {
                    "file_path": "src/old_guard.py",
                    "start_line": 5,
                    "end_line": 5,
                    "line_side": "LEFT",
                    "severity": "HIGH",
                    "category": "SECURITY",
                    "title": "Deleted token verification",
                    "description": "File containing verify_token was deleted.",
                },
                {
                    "file_path": "src/auth.py",
                    "start_line": 20,
                    "end_line": 21,
                    "line_side": "RIGHT",
                    "severity": "MEDIUM",
                    "category": "LOGIC",
                    "title": "RIGHT on deleted-only line",
                    "description": "RIGHT-side finding must not fall back to deleted_lines.",
                },
                {
                    "file_path": "src/old_guard.py",
                    "start_line": 5,
                    "end_line": 5,
                    "severity": "LOW",
                    "category": "LOGIC",
                    "title": "Missing line_side on deleted file",
                    "description": (
                        "Defaults to RIGHT and is rejected since no new-file lines exist."
                    ),
                },
            ],
            "review_status": "COMPLETED",
        }
    )
    result = validate_llm_review_output(payload, pr_diff)
    assert len(result.valid_findings) == 0
    assert len(result.unanchored_findings) == 2
    assert all(f.status == FindingStatus.UNANCHORED for f in result.unanchored_findings)
    assert result.unanchored_findings[0].unanchored_reason == "DELETED_CODE"
    assert result.unanchored_findings[1].unanchored_reason == "DELETED_FILE"
    assert "deleted" in result.unanchored_findings[0].reason.lower()
    assert len(result.rejected_findings) == 2
    assert all(r.status == FindingStatus.REJECTED for r in result.rejected_findings)
    assert all(r.validation_status == "INVALID_LINE" for r in result.rejected_findings)


def test_ambiguous_same_line_number_distinguishes_left_deleted_from_right_new() -> None:
    pr_diff = PullRequestDiff(
        repository="org/repo",
        pr_number=12,
        files=[
            ChangedFile(
                path="src/auth.py",
                change_type=FileChangeType.MODIFIED,
                additions=1,
                deletions=1,
                patch="@@ -10,2 +10,2 @@\n-old_check()\n+new_check()\n keep()",
                changed_lines={10},
                hunk_lines={10, 11},
                deleted_lines={10},
            )
        ],
        additions=1,
        deletions=1,
        files_changed=1,
    )
    payload = json.dumps(
        {
            "summary": "Collision on line 10.",
            "findings": [
                {
                    "file_path": "src/auth.py",
                    "start_line": 10,
                    "end_line": 10,
                    "line_side": "LEFT",
                    "severity": "HIGH",
                    "category": "SECURITY",
                    "title": "Removed old_check",
                    "description": "Deleting old_check on LEFT line 10 removes guard.",
                },
                {
                    "file_path": "src/auth.py",
                    "start_line": 10,
                    "end_line": 10,
                    "line_side": "RIGHT",
                    "severity": "MEDIUM",
                    "category": "LOGIC",
                    "title": "Issue in new_check",
                    "description": "new_check on RIGHT line 10 has edge case.",
                },
                {
                    "file_path": "src/auth.py",
                    "start_line": 11,
                    "end_line": 11,
                    "line_side": "LEFT",
                    "severity": "LOW",
                    "category": "LOGIC",
                    "title": "Invalid LEFT line",
                    "description": "Line 11 is in hunk_lines (RIGHT), not deleted_lines (LEFT).",
                },
            ],
            "review_status": "COMPLETED",
        }
    )
    result = validate_llm_review_output(payload, pr_diff)
    assert len(result.valid_findings) == 1
    assert result.valid_findings[0].line_side == LineSide.RIGHT
    assert result.valid_findings[0].title == "Issue in new_check"

    assert len(result.unanchored_findings) == 1
    assert result.unanchored_findings[0].finding.line_side == LineSide.LEFT
    assert result.unanchored_findings[0].unanchored_reason == "DELETED_CODE"

    assert len(result.rejected_findings) == 1
    assert result.rejected_findings[0].validation_status == "INVALID_LINE"


def test_normalizes_near_miss_category_aliases_and_casing() -> None:
    payload = json.dumps(
        {
            "summary": "Normalized alias.",
            "findings": [
                {
                    "file_path": "src/calc.py",
                    "start_line": 11,
                    "end_line": 11,
                    "line_side": "right",
                    "severity": "high",
                    "category": "COMPILATION",
                    "title": "Type mismatch",
                    "description": "Invalid type passed to helper.",
                }
            ],
            "review_status": "COMPLETED",
        }
    )
    result = validate_llm_review_output(payload, _sample_pr_diff())
    assert len(result.valid_findings) == 1
    assert result.valid_findings[0].category.value == "LOGIC"
    assert result.valid_findings[0].severity.value == "HIGH"
    assert result.valid_findings[0].line_side == LineSide.RIGHT


def test_low_confidence_finding_is_rejected() -> None:
    payload = json.dumps(
        {
            "summary": "Speculative finding.",
            "findings": [
                {
                    "file_path": "src/calc.py",
                    "start_line": 11,
                    "end_line": 11,
                    "severity": "LOW",
                    "category": "LOGIC",
                    "title": "Maybe an edge case",
                    "description": "Speculative issue.",
                    "confidence": 0.45,
                }
            ],
            "review_status": "COMPLETED",
        }
    )
    result = validate_llm_review_output(payload, _sample_pr_diff())
    assert len(result.valid_findings) == 0
    assert len(result.rejected_findings) == 1
    assert result.rejected_findings[0].validation_status == "LOW_CONFIDENCE"
