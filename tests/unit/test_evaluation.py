import json
from pathlib import Path

import pytest

from app.core.config import (
    ExecutionMode,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)
from app.domain.models import (
    Category,
    LineSide,
    ReviewFinding,
    Severity,
)
from app.evaluation.importer import sample_hf_codereview_rows
from app.evaluation.manifest import (
    BenchmarkCase,
    BenchmarkManifest,
    ExpectedBug,
    load_manifest,
    validate_manifest,
)
from app.evaluation.matcher import MatchStatus, match_findings_to_ground_truth
from app.evaluation.report import compute_evaluation_metrics, format_markdown_report
from app.evaluation.runner import ExperimentKind, run_evaluation
from app.integrations.llm.mock import MockLLMProvider

SAMPLE_DIFF = """diff --git a/src/calc.py b/src/calc.py
index 111..222 100644
--- a/src/calc.py
+++ b/src/calc.py
@@ -10,2 +10,3 @@
 def divide(a, b):
+    # divide
     return a / b
"""


def test_validate_manifest_accepts_valid_case_and_rejects_out_of_hunk_bug(
    tmp_path: Path,
) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    diff_path = raw_dir / "case-1.diff"
    diff_path.write_text(SAMPLE_DIFF, encoding="utf-8")

    valid_manifest = BenchmarkManifest(
        dataset_version="v-test",
        cases=[
            BenchmarkCase(
                case_id="case-1",
                diff_file="raw/case-1.diff",
                contains_bug=True,
                language="Python",
                expected_bugs=[
                    ExpectedBug(
                        bug_id="case-1-b1",
                        category=Category.RUNTIME,
                        severity=Severity.HIGH,
                        file_path="src/calc.py",
                        start_line=11,
                        end_line=12,
                        description="Division by zero.",
                    )
                ],
            )
        ],
    )
    errors = validate_manifest(valid_manifest, base_dir=tmp_path)
    assert errors == []

    bad_manifest = BenchmarkManifest(
        dataset_version="v-test",
        cases=[
            BenchmarkCase(
                case_id="case-1",
                diff_file="raw/case-1.diff",
                contains_bug=True,
                language="Python",
                expected_bugs=[
                    ExpectedBug(
                        bug_id="case-1-b1",
                        category=Category.RUNTIME,
                        severity=Severity.HIGH,
                        file_path="src/calc.py",
                        start_line=999,
                        end_line=999,
                        description="Line 999 not in diff.",
                    )
                ],
            )
        ],
    )
    bad_errors = validate_manifest(bad_manifest, base_dir=tmp_path)
    assert len(bad_errors) == 1
    assert "999" in bad_errors[0]


def test_matcher_scores_tp_fp_fn_and_needs_adjudication_accurately() -> None:
    expected = [
        ExpectedBug(
            bug_id="b1",
            category=Category.RUNTIME,
            severity=Severity.HIGH,
            file_path="src/calc.py",
            start_line=12,
            end_line=12,
            description="Division by zero.",
        ),
        ExpectedBug(
            bug_id="b2",
            category=Category.SECURITY,
            severity=Severity.CRITICAL,
            file_path="src/auth.py",
            start_line=30,
            end_line=32,
            description="Missing auth check.",
        ),
        ExpectedBug(
            bug_id="b3",
            category=Category.PERFORMANCE,
            severity=Severity.MEDIUM,
            file_path="src/slow.py",
            start_line=5,
            end_line=6,
            description="N+1 query in loop.",
        ),
    ]
    findings = [
        # TP within ±5 line tolerance, exact category, slightly different severity
        ReviewFinding(
            file_path="src/calc.py",
            start_line=10,
            end_line=10,
            line_side=LineSide.RIGHT,
            severity=Severity.MEDIUM,
            category=Category.RUNTIME,
            title="Div zero",
            description="b may be zero.",
        ),
        # Duplicate on same bug b1 -> FP (noise)
        ReviewFinding(
            file_path="src/calc.py",
            start_line=12,
            end_line=12,
            line_side=LineSide.RIGHT,
            severity=Severity.HIGH,
            category=Category.RUNTIME,
            title="Duplicate div zero",
            description="Again b may be zero.",
        ),
        # Same file/line as b2 but incompatible category -> NEEDS_ADJUDICATION
        ReviewFinding(
            file_path="src/auth.py",
            start_line=31,
            end_line=31,
            line_side=LineSide.RIGHT,
            severity=Severity.HIGH,
            category=Category.LOGIC,
            title="Condition issue",
            description="Auth branch looks wrong.",
        ),
    ]

    matches = match_findings_to_ground_truth(
        case_id="case-1",
        expected_bugs=expected,
        findings=findings,
        line_tolerance=5,
    )
    statuses = [m.match_status for m in matches]
    assert statuses.count(MatchStatus.TP) == 1
    assert statuses.count(MatchStatus.FP) == 1
    assert statuses.count(MatchStatus.NEEDS_ADJUDICATION) == 1
    assert statuses.count(MatchStatus.FN) == 1


def test_sample_hf_codereview_rows_stratifies_and_wraps_diff_context(tmp_path: Path) -> None:
    rows = [
        {
            "repo_name": f"org/repo-{i % 3}",
            "pr_number": i,
            "pr_title": "Fix bug",
            "file_path": "src/handler.py" if i % 2 == 0 else "src/handler.ts",
            "language": "Python" if i % 2 == 0 else "TypeScript",
            "comment_type": ["bug", "security", "performance", "nitpick"][i % 4],
            "quality_score": 0.9 if i != 1 else 0.3,
            "is_negative": i >= 8,
            "comment_line": 2,
            "reviewer_comment": "No issues found." if i >= 8 else "Potential null deref.",
            "diff_context": "@@ -1,2 +1,3 @@\n def f(x):\n+    return x.id\n",
        }
        for i in range(12)
    ]
    manifest = sample_hf_codereview_rows(
        rows,
        output_dir=tmp_path,
        dataset_version="hf-test-v1",
        target_total=4,
        max_per_repo=2,
        seed=42,
    )
    assert len(manifest.cases) <= 4
    # Low-quality (0.3) and nitpick rows must be excluded
    for case in manifest.cases:
        diff_file = tmp_path / case.diff_file
        assert diff_file.exists()
        assert "diff --git " in diff_file.read_text(encoding="utf-8")
    errors = validate_manifest(manifest, base_dir=tmp_path)
    assert errors == []


async def test_run_evaluation_and_compute_metrics_in_test_mode(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "bug.diff").write_text(SAMPLE_DIFF, encoding="utf-8")
    (raw_dir / "clean.diff").write_text(SAMPLE_DIFF, encoding="utf-8")

    manifest = BenchmarkManifest(
        dataset_version="v-test",
        cases=[
            BenchmarkCase(
                case_id="bug-1",
                diff_file="raw/bug.diff",
                contains_bug=True,
                language="Python",
                expected_bugs=[
                    ExpectedBug(
                        bug_id="b1",
                        category=Category.RUNTIME,
                        severity=Severity.HIGH,
                        file_path="src/calc.py",
                        start_line=11,
                        end_line=12,
                        description="Division by zero.",
                    )
                ],
            ),
            BenchmarkCase(
                case_id="clean-1",
                diff_file="raw/clean.diff",
                contains_bug=False,
                language="Python",
                expected_bugs=[],
            ),
        ],
    )

    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pricing_cfg = load_pricing_config(Path("configs/pricing.yaml"))

    payload = json.dumps(
        {
            "summary": "Found issue.",
            "review_status": "COMPLETED",
            "findings": [
                {
                    "file_path": "src/calc.py",
                    "start_line": 12,
                    "end_line": 12,
                    "line_side": "RIGHT",
                    "severity": "HIGH",
                    "category": "RUNTIME",
                    "title": "Div zero",
                    "description": "Divisor can be zero.",
                }
            ],
        }
    )
    run_result = await run_evaluation(
        manifest=manifest,
        base_dir=tmp_path,
        experiment=ExperimentKind.ROUTED,
        execution_mode=ExecutionMode.TEST,
        provider=MockLLMProvider(fixed_content=payload, input_tokens=100, output_tokens=30),
        models_cfg=models_cfg,
        routing_cfg=routing_cfg,
        pricing_cfg=pricing_cfg,
    )
    metrics = compute_evaluation_metrics(run_result)
    assert metrics.total_cases == 2
    assert metrics.tp == 1
    # clean-1 also received the fixed finding -> 1 FP on clean PR
    assert metrics.fp == 1
    assert metrics.clean_pr_fpr == pytest.approx(1.0)
    assert metrics.precision == pytest.approx(0.5)
    assert metrics.recall == pytest.approx(1.0)
    assert metrics.line_match_recall == pytest.approx(1.0)
    md = format_markdown_report(metrics)
    assert "Precision" in md and "Line-Match Recall (TP + Adj)" in md


def test_committed_starter_dataset_v1_validates_cleanly() -> None:
    manifest = load_manifest(Path("datasets/manifests/v1.json"))
    assert len(manifest.cases) == 30
    assert sum(1 for c in manifest.cases if c.contains_bug) == 23
    assert sum(1 for c in manifest.cases if not c.contains_bug) == 7
    errors = validate_manifest(manifest, base_dir=Path("datasets"))
    assert errors == []
