from pathlib import Path

from pydantic import BaseModel, Field

from app.diff.parser import parse_unified_diff
from app.domain.models import Category, Severity


class ExpectedBug(BaseModel):
    """Ground-truth defect annotation for a benchmark case."""

    bug_id: str = Field(min_length=1)
    category: Category
    severity: Severity
    file_path: str = Field(min_length=1)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    description: str = Field(min_length=1)


class BenchmarkCase(BaseModel):
    """Single PR diff benchmark case."""

    case_id: str = Field(min_length=1)
    diff_file: str = Field(min_length=1)
    contains_bug: bool
    language: str = Field(default="Python", min_length=1)
    source_repo: str | None = None
    expected_bugs: list[ExpectedBug] = Field(default_factory=list)


class BenchmarkManifest(BaseModel):
    """Versioned collection of benchmark cases."""

    dataset_version: str = Field(min_length=1)
    cases: list[BenchmarkCase] = Field(min_length=1)


def load_manifest(path: Path) -> BenchmarkManifest:
    """Load and validate a benchmark manifest JSON file."""
    return BenchmarkManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _norm_path(path: str) -> str:
    cleaned = path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def validate_manifest(
    manifest: BenchmarkManifest,
    *,
    base_dir: Path,
    max_estimated_tokens: int = 4500,
) -> list[str]:
    """Validate all diff files, line mappings, and token budgets offline."""
    errors: list[str] = []
    seen_ids: set[str] = set()

    for case in manifest.cases:
        if case.case_id in seen_ids:
            errors.append(f"[{case.case_id}] Duplicate case_id.")
            continue
        seen_ids.add(case.case_id)

        if case.contains_bug and not case.expected_bugs:
            errors.append(f"[{case.case_id}] contains_bug=True requires expected_bugs.")
        if not case.contains_bug and case.expected_bugs:
            errors.append(f"[{case.case_id}] contains_bug=False must have empty expected_bugs.")

        diff_path = base_dir / case.diff_file
        if not diff_path.exists():
            errors.append(f"[{case.case_id}] Diff file missing: {case.diff_file}")
            continue

        diff_text = diff_path.read_text(encoding="utf-8")
        if len(diff_text) // 4 > max_estimated_tokens:
            errors.append(
                f"[{case.case_id}] Diff exceeds max_estimated_tokens ({max_estimated_tokens})."
            )

        try:
            pr_diff = parse_unified_diff(diff_text, repository=case.source_repo or "eval/repo")
        except ValueError as exc:
            errors.append(f"[{case.case_id}] Diff parse error: {exc}")
            continue

        files_by_path = {_norm_path(f.path): f for f in pr_diff.files}
        for bug in case.expected_bugs:
            norm_bug_path = _norm_path(bug.file_path)
            target = files_by_path.get(norm_bug_path)
            if target is None:
                errors.append(
                    f"[{case.case_id}/{bug.bug_id}] File '{bug.file_path}' not found in diff."
                )
                continue

            valid_lines = target.hunk_lines | target.deleted_lines
            line_range = range(bug.start_line, bug.end_line + 1)
            if not any(line in valid_lines for line in line_range):
                errors.append(
                    f"[{case.case_id}/{bug.bug_id}] Lines {bug.start_line}-{bug.end_line} "
                    f"do not exist in diff hunk/deleted lines for '{bug.file_path}'."
                )

    return errors
