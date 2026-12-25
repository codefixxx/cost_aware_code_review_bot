import math

from pydantic import BaseModel

from app.domain.models import ReviewStatus
from app.evaluation.matcher import MatchStatus
from app.evaluation.runner import EvaluationRunResult, ExperimentKind


class EvaluationMetrics(BaseModel):
    """Aggregated quality, cost, and latency metrics for an evaluation run."""

    dataset_version: str
    experiment: ExperimentKind
    total_cases: int
    completed_cases: int
    failed_cases: int
    tp: int
    fp: int
    fn: int
    needs_adjudication: int
    precision: float
    recall: float
    line_match_recall: float
    f1: float
    clean_pr_fpr: float
    total_input_tokens: int
    total_output_tokens: int
    total_actual_cost_usd: float
    total_estimated_cost_usd: float | None
    p50_latency_ms: float
    p95_latency_ms: float


def _percentile(sorted_values: list[int], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = (len(sorted_values) - 1) * pct
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(sorted_values[low])
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (rank - low)


def compute_evaluation_metrics(run: EvaluationRunResult) -> EvaluationMetrics:
    """Compute precision, recall, F1, clean-PR FPR, token totals, and latency percentiles."""
    tp = fp = fn = adj = 0
    clean_total = 0
    clean_with_fp = 0
    total_in = 0
    total_out = 0
    total_actual = 0.0
    est_values: list[float] = []
    latencies: list[int] = []
    completed = 0
    failed = 0

    for rec in run.records:
        if rec.review_status == ReviewStatus.FAILED:
            failed += 1
        else:
            completed += 1
            latencies.append(rec.latency_ms)

        if rec.input_tokens is not None:
            total_in += rec.input_tokens
        if rec.output_tokens is not None:
            total_out += rec.output_tokens
        if rec.actual_cost_usd is not None:
            total_actual += rec.actual_cost_usd
        if rec.estimated_cost_usd is not None:
            est_values.append(rec.estimated_cost_usd)

        case_fp = 0
        for m in rec.matches:
            if m.match_status == MatchStatus.TP:
                tp += 1
            elif m.match_status == MatchStatus.FP:
                fp += 1
                case_fp += 1
            elif m.match_status == MatchStatus.FN:
                fn += 1
            elif m.match_status == MatchStatus.NEEDS_ADJUDICATION:
                adj += 1

        if not rec.contains_bug:
            clean_total += 1
            if case_fp > 0:
                clean_with_fp += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    line_match_recall = (tp + adj) / (tp + adj + fn) if (tp + adj + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    clean_fpr = clean_with_fp / clean_total if clean_total > 0 else 0.0

    latencies.sort()
    return EvaluationMetrics(
        dataset_version=run.dataset_version,
        experiment=run.experiment,
        total_cases=len(run.records),
        completed_cases=completed,
        failed_cases=failed,
        tp=tp,
        fp=fp,
        fn=fn,
        needs_adjudication=adj,
        precision=round(precision, 4),
        recall=round(recall, 4),
        line_match_recall=round(line_match_recall, 4),
        f1=round(f1, 4),
        clean_pr_fpr=round(clean_fpr, 4),
        total_input_tokens=total_in,
        total_output_tokens=total_out,
        total_actual_cost_usd=round(total_actual, 8),
        total_estimated_cost_usd=round(sum(est_values), 8) if est_values else None,
        p50_latency_ms=round(_percentile(latencies, 0.50), 2),
        p95_latency_ms=round(_percentile(latencies, 0.95), 2),
    )


def format_markdown_report(metrics: EvaluationMetrics) -> str:
    """Format a readable Markdown summary table for an evaluation run."""
    est = (
        f"${metrics.total_estimated_cost_usd:.6f}"
        if metrics.total_estimated_cost_usd is not None
        else "N/A"
    )
    return "\n".join(
        [
            f"### Evaluation Report — `{metrics.experiment.value}` (`{metrics.dataset_version}`)",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Cases (Completed / Failed) | {metrics.completed_cases} / {metrics.failed_cases} |",
            f"| TP / FP / FN / Needs Adj | {metrics.tp} / {metrics.fp} / "
            f"{metrics.fn} / {metrics.needs_adjudication} |",
            f"| Precision | {metrics.precision:.2%} |",
            f"| Recall (Strict Category) | {metrics.recall:.2%} |",
            f"| Line-Match Recall (TP + Adj) | {metrics.line_match_recall:.2%} |",
            f"| F1 Score | {metrics.f1:.2%} |",
            f"| Clean-PR False-Positive Rate | {metrics.clean_pr_fpr:.2%} |",
            f"| Tokens (Input / Output) | {metrics.total_input_tokens} / "
            f"{metrics.total_output_tokens} |",
            f"| Actual Spend / Est. Equiv. | ${metrics.total_actual_cost_usd:.6f} / {est} |",
            f"| Latency (p50 / p95 ms, n={metrics.completed_cases}) | "
            f"{metrics.p50_latency_ms} / {metrics.p95_latency_ms} |",
        ]
    )
