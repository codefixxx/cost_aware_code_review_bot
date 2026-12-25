import asyncio
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field

from app.core.config import (
    ExecutionMode,
    ModelsConfig,
    PricingConfig,
    RoutingConfig,
    RoutingThresholds,
)
from app.diff.parser import parse_unified_diff
from app.domain.models import LLMResponse, ReviewStatus
from app.evaluation.manifest import BenchmarkManifest
from app.evaluation.matcher import FindingMatch, match_findings_to_ground_truth
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.replay import ReplayLLMProvider
from app.reviewer.orchestrator import ReviewExecutionResult, ReviewOrchestrator
from app.reviewer.prompts import build_system_prompt, build_user_prompt


class ExperimentKind(StrEnum):
    """Benchmark configurations under comparison."""

    SMALL_EVERYWHERE = "gpt-oss-20b"
    LARGE_EVERYWHERE = "gpt-oss-120b"
    ROUTED = "routed"


class CaseRunRecord(BaseModel):
    """Single benchmark case execution result + ground-truth matches."""

    case_id: str
    contains_bug: bool
    language: str
    requested_model: str
    actual_model: str | None = None
    route_reason: str
    review_status: ReviewStatus
    input_tokens: int | None = None
    output_tokens: int | None = None
    actual_cost_usd: float | None = None
    estimated_cost_usd: float | None = None
    latency_ms: int = 0
    failure_reason: str | None = None
    matches: list[FindingMatch] = Field(default_factory=list)


class EvaluationRunResult(BaseModel):
    """Complete output of an evaluation experiment."""

    dataset_version: str
    experiment: ExperimentKind
    execution_mode: ExecutionMode
    records: list[CaseRunRecord] = Field(default_factory=list)


def _experiment_routing_config(
    experiment: ExperimentKind,
    base_routing: RoutingConfig,
) -> RoutingConfig:
    if experiment == ExperimentKind.ROUTED:
        return base_routing
    if experiment == ExperimentKind.SMALL_EVERYWHERE:
        return RoutingConfig(
            policy_version=f"{base_routing.policy_version}-force-small",
            thresholds=RoutingThresholds(
                max_small_changed_lines=100_000,
                max_small_files=10_000,
                max_pr_diff_lines=base_routing.thresholds.max_pr_diff_lines,
                max_pr_files=base_routing.thresholds.max_pr_files,
            ),
            high_risk_path_patterns=[],
            high_risk_content_patterns=[],
            low_risk_extensions=base_routing.low_risk_extensions,
        )
    return RoutingConfig(
        policy_version=f"{base_routing.policy_version}-force-large",
        thresholds=RoutingThresholds(
            max_small_changed_lines=1,
            max_small_files=1,
            max_pr_diff_lines=base_routing.thresholds.max_pr_diff_lines,
            max_pr_files=base_routing.thresholds.max_pr_files,
        ),
        high_risk_path_patterns=[""],
        high_risk_content_patterns=[],
        low_risk_extensions=[],
    )


class RecordingFixtureProvider:
    """Wraps a live LLMProvider and persists responses as immutable JSON fixtures."""

    def __init__(self, inner: LLMProvider, fixtures_dir: Path) -> None:
        self._inner = inner
        self._fixtures_dir = fixtures_dir
        self._fixtures_dir.mkdir(parents=True, exist_ok=True)
        self.new_calls = 0

    async def generate(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> LLMResponse:
        key = ReplayLLMProvider.build_key(model, user_prompt)
        safe_name = key.replace("/", "--").replace("::", "__")
        fixture_path = self._fixtures_dir / f"{safe_name}.json"
        if fixture_path.exists():
            return LLMResponse.model_validate_json(fixture_path.read_text(encoding="utf-8"))

        resp = await self._inner.generate(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
        self.new_calls += 1
        fixture_path.write_text(resp.model_dump_json(indent=2), encoding="utf-8")
        return resp


def load_fixtures_from_dir(fixtures_dir: Path) -> dict[str, LLMResponse]:
    """Load all recorded immutable LLMResponse fixtures for EVALUATION replay."""
    fixtures: dict[str, LLMResponse] = {}
    if not fixtures_dir.exists():
        return fixtures
    for path in fixtures_dir.glob("*.json"):
        resp = LLMResponse.model_validate_json(path.read_text(encoding="utf-8"))
        key = path.stem.replace("__", "::").replace("--", "/")
        fixtures[key] = resp
    return fixtures


async def run_evaluation(
    *,
    manifest: BenchmarkManifest,
    base_dir: Path,
    experiment: ExperimentKind,
    execution_mode: ExecutionMode,
    provider: LLMProvider,
    models_cfg: ModelsConfig,
    routing_cfg: RoutingConfig,
    pricing_cfg: PricingConfig,
    delay_seconds: float = 0.0,
    max_new_calls: int | None = None,
    fixtures_dir: Path | None = None,
    line_tolerance: int = 5,
) -> EvaluationRunResult:
    """Execute a benchmark experiment across all manifest cases."""
    active_routing = _experiment_routing_config(experiment, routing_cfg)
    active_provider: LLMProvider = provider
    recorder: RecordingFixtureProvider | None = None
    if execution_mode == ExecutionMode.LIVE and fixtures_dir is not None:
        recorder = RecordingFixtureProvider(provider, fixtures_dir)
        active_provider = recorder

    orchestrator = ReviewOrchestrator(
        provider=active_provider,
        models_cfg=models_cfg,
        routing_cfg=active_routing,
        pricing_cfg=pricing_cfg,
    )

    records: list[CaseRunRecord] = []
    for idx, case in enumerate(manifest.cases):
        if (
            max_new_calls is not None
            and recorder is not None
            and recorder.new_calls >= max_new_calls
        ):
            break

        diff_text = (base_dir / case.diff_file).read_text(encoding="utf-8")
        pr_diff = parse_unified_diff(
            diff_text,
            repository=case.source_repo or "eval/repo",
            pr_number=idx + 1,
        )

        # Ensure fixture key matches system+user prompt deterministically
        _ = build_system_prompt(), build_user_prompt
        calls_before = recorder.new_calls if recorder is not None else 0
        result: ReviewExecutionResult = await orchestrator.review_pr(pr_diff)

        all_findings = result.valid_findings + [u.finding for u in result.unanchored_findings]
        matches = match_findings_to_ground_truth(
            case_id=case.case_id,
            expected_bugs=case.expected_bugs,
            findings=all_findings,
            line_tolerance=line_tolerance,
        )

        records.append(
            CaseRunRecord(
                case_id=case.case_id,
                contains_bug=case.contains_bug,
                language=case.language,
                requested_model=result.requested_model,
                actual_model=result.actual_model,
                route_reason=result.routing_decision.route_reason,
                review_status=result.review_status,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
                actual_cost_usd=result.cost.actual_cost_usd,
                estimated_cost_usd=result.cost.estimated_equivalent_cost_usd,
                latency_ms=result.latency_ms,
                failure_reason=result.failure_reason,
                matches=matches,
            )
        )

        made_live_call = recorder is None or recorder.new_calls > calls_before
        if delay_seconds > 0 and made_live_call and idx + 1 < len(manifest.cases):
            await asyncio.sleep(delay_seconds)

    return EvaluationRunResult(
        dataset_version=manifest.dataset_version,
        experiment=experiment,
        execution_mode=execution_mode,
        records=records,
    )
