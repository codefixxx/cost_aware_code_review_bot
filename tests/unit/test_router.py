from pathlib import Path

from app.core.config import (
    RoutingConfig,
    RoutingThresholds,
    load_models_config,
    load_routing_config,
)
from app.domain.models import (
    ChangedFile,
    FileChangeType,
    ModelTier,
    PullRequestDiff,
    RiskLevel,
)
from app.routing.router import classify_risk, route_pull_request


def _make_diff(
    files: list[ChangedFile],
    *,
    additions: int | None = None,
    deletions: int | None = None,
) -> PullRequestDiff:
    total_add = additions if additions is not None else sum(f.additions for f in files)
    total_del = deletions if deletions is not None else sum(f.deletions for f in files)
    return PullRequestDiff(
        repository="org/repo",
        pr_number=1,
        files=files,
        additions=total_add,
        deletions=total_del,
        files_changed=len(files),
    )


def _file(
    path: str,
    *,
    additions: int = 5,
    deletions: int = 2,
    patch: str | None = "@@ -1,2 +1,5 @@\n+x = 1",
    skip_reason: str | None = None,
) -> ChangedFile:
    return ChangedFile(
        path=path,
        change_type=FileChangeType.MODIFIED,
        additions=additions,
        deletions=deletions,
        patch=patch,
        changed_lines={1} if patch else set(),
        skip_reason=skip_reason,
    )


def test_small_low_risk_pr_routes_to_small_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pr_diff = _make_diff([_file("src/utils/formatting.py", additions=8, deletions=2)])

    decision = route_pull_request(pr_diff, routing_cfg, models_cfg)
    assert decision.tier == ModelTier.SMALL
    assert decision.model_id == "openai/gpt-oss-20b"
    assert decision.route_reason == "small_low_risk"
    assert decision.policy_version == routing_cfg.policy_version
    assert decision.risk_assessment.risk_level == RiskLevel.LOW


def test_high_risk_path_overrides_small_diff_and_routes_to_large_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pr_diff = _make_diff([_file("src/auth/session.py", additions=1, deletions=1)])

    decision = route_pull_request(pr_diff, routing_cfg, models_cfg)
    assert decision.tier == ModelTier.LARGE
    assert decision.model_id == "openai/gpt-oss-120b"
    assert decision.route_reason == "high_risk_path"
    assert decision.risk_assessment.risk_level == RiskLevel.HIGH
    assert any("auth" in s for s in decision.risk_assessment.signals)


def test_high_risk_content_in_innocent_filename_routes_to_large_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pr_diff = _make_diff(
        [
            _file(
                "src/helpers/misc.py",
                additions=3,
                deletions=0,
                patch=(
                    "@@ -1,1 +1,3 @@\n"
                    "+def verify(token, secret):\n"
                    "+    return hmac.compare_digest(token, secret)"
                ),
            )
        ]
    )

    decision = route_pull_request(pr_diff, routing_cfg, models_cfg)
    assert decision.tier == ModelTier.LARGE
    assert decision.model_id == "openai/gpt-oss-120b"
    assert decision.route_reason == "high_risk_content"
    assert decision.risk_assessment.risk_level == RiskLevel.HIGH


def test_large_diff_exceeding_line_threshold_routes_to_large_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = RoutingConfig(
        policy_version="routing-test",
        thresholds=RoutingThresholds(
            max_small_changed_lines=20,
            max_small_files=3,
            max_pr_diff_lines=1500,
            max_pr_files=25,
        ),
        high_risk_path_patterns=[],
        high_risk_content_patterns=[],
        low_risk_extensions=[".md"],
    )
    pr_diff = _make_diff([_file("src/calc.py", additions=15, deletions=10)])

    decision = route_pull_request(pr_diff, routing_cfg, models_cfg)
    assert decision.tier == ModelTier.LARGE
    assert decision.route_reason == "large_diff"


def test_many_files_exceeding_file_threshold_routes_to_large_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = RoutingConfig(
        policy_version="routing-test",
        thresholds=RoutingThresholds(
            max_small_changed_lines=500,
            max_small_files=2,
            max_pr_diff_lines=1500,
            max_pr_files=25,
        ),
        high_risk_path_patterns=[],
        high_risk_content_patterns=[],
        low_risk_extensions=[".md"],
    )
    pr_diff = _make_diff(
        [
            _file("src/a.py", additions=2, deletions=0),
            _file("src/b.py", additions=2, deletions=0),
            _file("src/c.py", additions=2, deletions=0),
        ]
    )

    decision = route_pull_request(pr_diff, routing_cfg, models_cfg)
    assert decision.tier == ModelTier.LARGE
    assert decision.route_reason == "many_files"


def test_ambiguous_missing_patch_defaults_conservatively_to_large_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pr_diff = _make_diff(
        [
            _file(
                "src/mystery.py",
                additions=0,
                deletions=0,
                patch=None,
                skip_reason="missing_patch",
            )
        ]
    )

    risk = classify_risk(pr_diff, routing_cfg)
    decision = route_pull_request(pr_diff, routing_cfg, models_cfg)
    assert risk.risk_level == RiskLevel.HIGH
    assert decision.tier == ModelTier.LARGE
    assert decision.route_reason == "ambiguous_change"


def test_multilang_ts_nestjs_and_go_risk_patterns_route_to_large_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))

    ts_diff = _make_diff(
        [
            _file(
                "src/orders/runner.ts",
                additions=2,
                deletions=0,
                patch=(
                    "@@ -1,1 +1,2 @@\n"
                    "+import { execSync } from 'child_process';\n"
                    "+execSync(cmd);"
                ),
            )
        ]
    )
    ts_decision = route_pull_request(ts_diff, routing_cfg, models_cfg)
    assert ts_decision.tier == ModelTier.LARGE
    assert ts_decision.route_reason == "high_risk_content"

    go_diff = _make_diff(
        [
            _file(
                "internal/cache/store.go",
                additions=2,
                deletions=0,
                patch="@@ -5,1 +5,2 @@\n+var mu sync.Mutex\n+mu.Lock()",
            )
        ]
    )
    go_decision = route_pull_request(go_diff, routing_cfg, models_cfg)
    assert go_decision.tier == ModelTier.LARGE
    assert go_decision.route_reason == "high_risk_content"


def test_multilang_low_risk_ts_and_go_route_to_small_model() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))

    ts_simple = _make_diff(
        [
            _file(
                "src/utils/formatDate.ts",
                additions=3,
                deletions=1,
                patch=(
                    "@@ -1,2 +1,4 @@\n"
                    "+export function formatIso(d: Date): string {\n"
                    "+  return d.toISOString();\n"
                    "+}"
                ),
            )
        ]
    )
    decision = route_pull_request(ts_simple, routing_cfg, models_cfg)
    assert decision.tier == ModelTier.SMALL
    assert decision.route_reason == "small_low_risk"
