import random
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.diff.parser import parse_unified_diff
from app.domain.models import Category, Severity
from app.evaluation.manifest import BenchmarkCase, BenchmarkManifest, ExpectedBug

_ALLOWED_LANGUAGES = frozenset({"Python", "TypeScript", "JavaScript", "Go"})
_COMMENT_TYPE_TO_CATEGORY: dict[str, Category] = {
    "bug": Category.LOGIC,
    "security": Category.SECURITY,
    "performance": Category.PERFORMANCE,
}


def _wrap_diff_context(file_path: str, diff_context: str) -> str:
    stripped = diff_context.lstrip()
    if stripped.startswith("diff --git "):
        return diff_context if diff_context.endswith("\n") else diff_context + "\n"
    clean_path = file_path.replace("\\", "/").lstrip("./")
    body = diff_context if diff_context.endswith("\n") else diff_context + "\n"
    return (
        f"diff --git a/{clean_path} b/{clean_path}\n"
        f"--- a/{clean_path}\n"
        f"+++ b/{clean_path}\n"
        f"{body}"
    )


def sample_hf_codereview_rows(
    rows: Iterable[dict[str, Any]],
    *,
    output_dir: Path,
    dataset_version: str = "hf-codereview-v1",
    target_total: int = 80,
    min_quality_score: float = 0.7,
    max_per_repo: int = 3,
    max_diff_chars: int = 16000,
    seed: int = 42,
) -> BenchmarkManifest:
    """Filter and stratified-sample rows from ronantakizawa/github-codereview."""
    positives: list[dict[str, Any]] = []
    negatives: list[dict[str, Any]] = []

    for row in rows:
        lang = str(row.get("language", ""))
        if lang not in _ALLOWED_LANGUAGES:
            continue
        quality = float(row.get("quality_score", 0.0))
        if quality < min_quality_score:
            continue
        diff_ctx = str(row.get("diff_context", ""))
        if "@@ " not in diff_ctx or len(diff_ctx) > max_diff_chars:
            continue

        is_neg = bool(row.get("is_negative", False))
        if is_neg:
            negatives.append(row)
        else:
            ctype = str(row.get("comment_type", "")).lower()
            if ctype in _COMMENT_TYPE_TO_CATEGORY:
                positives.append(row)

    rng = random.Random(seed)
    rng.shuffle(positives)
    rng.shuffle(negatives)

    target_negatives = max(1, target_total // 4)
    target_positives = target_total - target_negatives

    raw_dir = output_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    cases: list[BenchmarkCase] = []
    repo_counts: dict[str, int] = defaultdict(int)

    def _try_add(row: dict[str, Any], *, is_neg: bool) -> bool:
        repo = str(row.get("repo_name", "unknown/repo"))
        if repo_counts[repo] >= max_per_repo:
            return False

        file_path = str(row.get("file_path", "src/file.py")).replace("\\", "/").lstrip("./")
        wrapped = _wrap_diff_context(file_path, str(row["diff_context"]))
        try:
            pr_diff = parse_unified_diff(wrapped, repository=repo)
        except ValueError:
            return False

        if not pr_diff.files or pr_diff.files[0].skip_reason is not None:
            return False

        target_file = pr_diff.files[0]
        valid_lines = sorted(target_file.hunk_lines | target_file.deleted_lines)
        if not valid_lines:
            return False

        case_idx = len(cases) + 1
        case_id = f"hf-{case_idx:03d}"
        rel_diff = f"raw/{case_id}.diff"
        (output_dir / rel_diff).write_text(wrapped, encoding="utf-8")

        expected_bugs: list[ExpectedBug] = []
        if not is_neg:
            raw_line = int(row.get("comment_line") or valid_lines[0])
            anchor_line = (
                raw_line
                if raw_line in valid_lines
                else min(valid_lines, key=lambda ln: abs(ln - raw_line))
            )
            ctype = str(row.get("comment_type", "bug")).lower()
            category = _COMMENT_TYPE_TO_CATEGORY.get(ctype, Category.LOGIC)
            severity = Severity.HIGH if category == Category.SECURITY else Severity.MEDIUM
            expected_bugs.append(
                ExpectedBug(
                    bug_id=f"{case_id}-b1",
                    category=category,
                    severity=severity,
                    file_path=target_file.path,
                    start_line=anchor_line,
                    end_line=anchor_line,
                    description=str(row.get("reviewer_comment", "Defect noted by reviewer."))[:500],
                )
            )

        cases.append(
            BenchmarkCase(
                case_id=case_id,
                diff_file=rel_diff,
                contains_bug=not is_neg,
                language=str(row.get("language", "Python")),
                source_repo=repo,
                expected_bugs=expected_bugs,
            )
        )
        repo_counts[repo] += 1
        return True

    added_pos = 0
    for row in positives:
        if added_pos >= target_positives:
            break
        if _try_add(row, is_neg=False):
            added_pos += 1

    added_neg = 0
    for row in negatives:
        if added_neg >= target_negatives or len(cases) >= target_total:
            break
        if _try_add(row, is_neg=True):
            added_neg += 1

    return BenchmarkManifest(dataset_version=dataset_version, cases=cases)
