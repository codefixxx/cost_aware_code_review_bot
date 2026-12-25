from enum import StrEnum

from pydantic import BaseModel

from app.domain.models import ReviewFinding
from app.evaluation.manifest import ExpectedBug


class MatchStatus(StrEnum):
    """Ground-truth matching classification."""

    TP = "TP"
    FP = "FP"
    FN = "FN"
    NEEDS_ADJUDICATION = "NEEDS_ADJUDICATION"


class AdjudicationSource(StrEnum):
    """Whether a match decision was automated or human-adjudicated."""

    AUTOMATED = "AUTOMATED"
    HUMAN = "HUMAN"


class FindingMatch(BaseModel):
    """Match record linking a generated finding and/or expected bug."""

    case_id: str
    expected_bug_id: str | None = None
    finding_index: int | None = None
    match_status: MatchStatus
    adjudication_source: AdjudicationSource = AdjudicationSource.AUTOMATED
    severity_exact: bool | None = None
    rationale: str


def _norm_path(path: str) -> str:
    cleaned = path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _lines_within_tolerance(
    f_start: int,
    f_end: int,
    b_start: int,
    b_end: int,
    tolerance: int,
) -> bool:
    return not (f_end < b_start - tolerance or f_start > b_end + tolerance)


def match_findings_to_ground_truth(
    *,
    case_id: str,
    expected_bugs: list[ExpectedBug],
    findings: list[ReviewFinding],
    line_tolerance: int = 5,
) -> list[FindingMatch]:
    """Match generated findings against expected bugs using ±N line tolerance."""
    matches: list[FindingMatch] = []
    matched_bug_ids: set[str] = set()

    for idx, finding in enumerate(findings):
        f_path = _norm_path(finding.file_path)
        exact_candidate: ExpectedBug | None = None
        ambiguous_candidate: ExpectedBug | None = None

        for bug in expected_bugs:
            if bug.bug_id in matched_bug_ids:
                continue
            if _norm_path(bug.file_path) != f_path:
                continue
            if not _lines_within_tolerance(
                finding.start_line,
                finding.end_line,
                bug.start_line,
                bug.end_line,
                line_tolerance,
            ):
                continue

            if finding.category == bug.category:
                exact_candidate = bug
                break
            ambiguous_candidate = bug

        if exact_candidate is not None:
            matched_bug_ids.add(exact_candidate.bug_id)
            matches.append(
                FindingMatch(
                    case_id=case_id,
                    expected_bug_id=exact_candidate.bug_id,
                    finding_index=idx,
                    match_status=MatchStatus.TP,
                    severity_exact=(finding.severity == exact_candidate.severity),
                    rationale=(
                        f"Matched {exact_candidate.bug_id} within ±{line_tolerance} lines "
                        f"and category {exact_candidate.category.value}."
                    ),
                )
            )
        elif ambiguous_candidate is not None:
            matched_bug_ids.add(ambiguous_candidate.bug_id)
            matches.append(
                FindingMatch(
                    case_id=case_id,
                    expected_bug_id=ambiguous_candidate.bug_id,
                    finding_index=idx,
                    match_status=MatchStatus.NEEDS_ADJUDICATION,
                    severity_exact=(finding.severity == ambiguous_candidate.severity),
                    rationale=(
                        f"Line overlap with {ambiguous_candidate.bug_id} but category mismatch "
                        f"({finding.category.value} vs {ambiguous_candidate.category.value})."
                    ),
                )
            )
        else:
            matches.append(
                FindingMatch(
                    case_id=case_id,
                    finding_index=idx,
                    match_status=MatchStatus.FP,
                    rationale="No unmatched expected bug within path/line tolerance.",
                )
            )

    for bug in expected_bugs:
        if bug.bug_id not in matched_bug_ids:
            matches.append(
                FindingMatch(
                    case_id=case_id,
                    expected_bug_id=bug.bug_id,
                    match_status=MatchStatus.FN,
                    rationale=f"Expected bug {bug.bug_id} was not detected.",
                )
            )

    return matches
