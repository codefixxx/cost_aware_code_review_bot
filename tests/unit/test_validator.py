import json

import pytest

from app.domain.models import (
    ChangedFile,
    FileChangeType,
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
    assert len(result.rejected_findings) == 1
    assert result.rejected_findings[0].validation_status == "INVALID_LINE"
