from app.core.config import ModelsConfig, RoutingConfig
from app.domain.models import (
    ModelTier,
    PullRequestDiff,
    RiskAssessment,
    RiskLevel,
    RoutingDecision,
)


def _match_path_signals(pr_diff: PullRequestDiff, patterns: list[str]) -> list[str]:
    signals: list[str] = []
    lowered_patterns = [p.lower() for p in patterns]
    for file in pr_diff.files:
        lower_path = file.path.lower()
        for pattern in lowered_patterns:
            if pattern in lower_path:
                signals.append(f"high_risk_path:{pattern}:{file.path}")
    return signals


def _match_content_signals(pr_diff: PullRequestDiff, patterns: list[str]) -> list[str]:
    signals: list[str] = []
    lowered_patterns = [p.lower() for p in patterns]
    for file in pr_diff.files:
        if not file.patch:
            continue
        changed_body = "\n".join(
            line[1:]
            for line in file.patch.splitlines()
            if (line.startswith("+") and not line.startswith("+++"))
            or (line.startswith("-") and not line.startswith("---"))
        ).lower()
        for pattern in lowered_patterns:
            if pattern in changed_body:
                signals.append(f"high_risk_content:{pattern}:{file.path}")
    return signals


def classify_risk(pr_diff: PullRequestDiff, routing_cfg: RoutingConfig) -> RiskAssessment:
    """Deterministically classify PR risk from paths, diff content, and size/ambiguity."""
    path_signals = _match_path_signals(pr_diff, routing_cfg.high_risk_path_patterns)
    content_signals = _match_content_signals(pr_diff, routing_cfg.high_risk_content_patterns)
    ambiguous_signals = [
        f"ambiguous_change:{file.path}:{file.skip_reason}"
        for file in pr_diff.files
        if file.skip_reason == "missing_patch"
    ]

    size_signals: list[str] = []
    total_changed_lines = pr_diff.additions + pr_diff.deletions
    if total_changed_lines > routing_cfg.thresholds.max_small_changed_lines:
        size_signals.append(
            f"large_diff:{total_changed_lines}>{routing_cfg.thresholds.max_small_changed_lines}"
        )
    if pr_diff.files_changed > routing_cfg.thresholds.max_small_files:
        size_signals.append(
            f"many_files:{pr_diff.files_changed}>{routing_cfg.thresholds.max_small_files}"
        )

    all_signals = path_signals + content_signals + ambiguous_signals + size_signals
    if all_signals:
        return RiskAssessment(
            risk_level=RiskLevel.HIGH,
            signals=all_signals,
            explanation="; ".join(all_signals),
            policy_version=routing_cfg.policy_version,
        )

    return RiskAssessment(
        risk_level=RiskLevel.LOW,
        signals=["small_low_risk"],
        explanation="Isolated, low-risk change within small-tier thresholds.",
        policy_version=routing_cfg.policy_version,
    )


def _select_route_reason(signals: list[str]) -> str:
    prefixes = (
        ("high_risk_path:", "high_risk_path"),
        ("high_risk_content:", "high_risk_content"),
        ("ambiguous_change:", "ambiguous_change"),
        ("large_diff:", "large_diff"),
        ("many_files:", "many_files"),
    )
    for prefix, reason in prefixes:
        if any(s.startswith(prefix) for s in signals):
            return reason
    return "small_low_risk"


def route_pull_request(
    pr_diff: PullRequestDiff,
    routing_cfg: RoutingConfig,
    models_cfg: ModelsConfig,
) -> RoutingDecision:
    """Select the configured model tier and explain the routing decision."""
    risk = classify_risk(pr_diff, routing_cfg)
    if risk.risk_level == RiskLevel.HIGH:
        reason = _select_route_reason(risk.signals)
        return RoutingDecision(
            tier=ModelTier.LARGE,
            model_id=models_cfg.tiers.large.model_id,
            route_reason=reason,
            policy_version=routing_cfg.policy_version,
            risk_assessment=risk,
        )

    return RoutingDecision(
        tier=ModelTier.SMALL,
        model_id=models_cfg.tiers.small.model_id,
        route_reason="small_low_risk",
        policy_version=routing_cfg.policy_version,
        risk_assessment=risk,
    )
