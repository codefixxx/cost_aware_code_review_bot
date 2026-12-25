import hashlib
import json
import time
from uuid import uuid4

from pydantic import BaseModel, Field

from app.cache.rate_limiter import RateLimitCoordinator
from app.cache.review_cache import (
    CachedReviewEntry,
    ReviewCache,
    ReviewCacheKeyInputs,
)
from app.core.config import ModelProfile, ModelsConfig, PricingConfig, RoutingConfig
from app.diff.parser import DiffLimits, PreparedDiff, prepare_diff_for_review
from app.domain.models import (
    CacheStatus,
    ModelTier,
    PullRequestDiff,
    ReviewFinding,
    ReviewStatus,
    RoutingDecision,
    TokenUsage,
)
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.errors import (
    LLMMalformedResponseError,
    LLMModelUnavailableError,
    LLMProviderError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMTransientError,
)
from app.observability.metrics import MetricsRecorder
from app.observability.tracing import TraceEvent, TraceRecorderProtocol
from app.reviewer.cost import CostBreakdown, calculate_cost
from app.reviewer.prompts import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    build_system_prompt,
    build_user_prompt,
)
from app.reviewer.validator import (
    InvalidReviewOutputError,
    RejectedFinding,
    UnanchoredFinding,
    ValidatedReviewResult,
    validate_llm_review_output,
)
from app.routing.router import route_pull_request


class ReviewExecutionResult(BaseModel):
    """Complete outcome of executing the PR review pipeline."""

    review_status: ReviewStatus
    summary: str
    valid_findings: list[ReviewFinding] = Field(default_factory=list)
    unanchored_findings: list[UnanchoredFinding] = Field(default_factory=list)
    rejected_findings: list[RejectedFinding] = Field(default_factory=list)
    routing_decision: RoutingDecision
    cache_status: CacheStatus
    provider: str
    requested_model: str
    actual_model: str | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    cost: CostBreakdown
    latency_ms: int = 0
    failure_reason: str | None = None
    skipped_files: dict[str, str] = Field(default_factory=dict)


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _map_provider_error(exc: LLMProviderError) -> str:
    if isinstance(exc, LLMQuotaExhaustedError):
        return "QUOTA_EXHAUSTED"
    if isinstance(exc, LLMRateLimitError):
        return "RATE_LIMITED"
    if isinstance(exc, LLMModelUnavailableError):
        return "PROVIDER_UNAVAILABLE"
    if isinstance(exc, LLMMalformedResponseError):
        return "INVALID_OUTPUT"
    if isinstance(exc, LLMTransientError):
        return "PROVIDER_TRANSIENT_ERROR"
    return "PROVIDER_ERROR"


def _combine_usage(first: TokenUsage | None, second: TokenUsage) -> TokenUsage:
    if first is None:
        return second
    has_in = first.input_tokens is not None or second.input_tokens is not None
    has_out = first.output_tokens is not None or second.output_tokens is not None
    in_tok = (first.input_tokens or 0) + (second.input_tokens or 0)
    out_tok = (first.output_tokens or 0) + (second.output_tokens or 0)
    return TokenUsage(
        input_tokens=in_tok if has_in else None,
        output_tokens=out_tok if has_out else None,
    )


class ReviewOrchestrator:
    """Coordinates diff prep, routing, caching, rate limiting, LLM call, and validation."""

    def __init__(
        self,
        *,
        provider: LLMProvider,
        models_cfg: ModelsConfig,
        routing_cfg: RoutingConfig,
        pricing_cfg: PricingConfig,
        cache: ReviewCache | None = None,
        rate_limiter: RateLimitCoordinator | None = None,
        diff_limits: DiffLimits | None = None,
        trace_recorder: TraceRecorderProtocol | None = None,
        metrics: MetricsRecorder | None = None,
    ) -> None:
        self._provider = provider
        self._models_cfg = models_cfg
        self._routing_cfg = routing_cfg
        self._pricing_cfg = pricing_cfg
        self._cache = cache
        self._rate_limiter = rate_limiter
        self._diff_limits = diff_limits
        self._trace_recorder = trace_recorder
        self._metrics = metrics

    def _build_cache_inputs(
        self,
        pr_diff: PullRequestDiff,
        prepared: PreparedDiff,
        decision: RoutingDecision,
    ) -> ReviewCacheKeyInputs:
        patch_payload = json.dumps(
            [(f.path, f.content_hash or "") for f in prepared.included_files],
            sort_keys=True,
        )
        context_payload = f"{pr_diff.base_sha or ''}:{pr_diff.head_sha or ''}"
        model_cfg_payload = self._models_cfg.model_dump_json()
        routing_cfg_payload = self._routing_cfg.model_dump_json()

        return ReviewCacheKeyInputs(
            repository_id=pr_diff.repository,
            patch_hash=_hash_text(patch_payload),
            context_hash=_hash_text(context_payload),
            prompt_version=PROMPT_VERSION,
            model_id=decision.model_id,
            model_config_hash=_hash_text(model_cfg_payload),
            schema_version=SCHEMA_VERSION,
            routing_config_hash=_hash_text(routing_cfg_payload),
        )

    async def review_pr(self, pr_diff: PullRequestDiff) -> ReviewExecutionResult:
        """Run the end-to-end PR review pipeline without publishing to GitHub."""
        start = time.perf_counter()
        prepared = prepare_diff_for_review(pr_diff, limits=self._diff_limits)
        decision = route_pull_request(pr_diff, self._routing_cfg, self._models_cfg)
        profile = (
            self._models_cfg.tiers.large
            if decision.tier == ModelTier.LARGE
            else self._models_cfg.tiers.small
        )

        if not prepared.included_files:
            status = ReviewStatus.PARTIAL if prepared.is_partial else ReviewStatus.NO_ISSUES
            return ReviewExecutionResult(
                review_status=status,
                summary="No reviewable files in diff.",
                routing_decision=decision,
                cache_status=CacheStatus.BYPASS,
                provider=self._models_cfg.provider,
                requested_model=decision.model_id,
                cost=calculate_cost(decision.model_id, TokenUsage(), self._pricing_cfg),
                latency_ms=int((time.perf_counter() - start) * 1000),
                skipped_files=prepared.skipped_files,
            )

        cache_inputs = self._build_cache_inputs(pr_diff, prepared, decision)
        cache_status = CacheStatus.BYPASS
        if self._cache is not None and not prepared.is_partial:
            cache_status, cached_entry = self._cache.get(cache_inputs)
            if cache_status == CacheStatus.HIT and cached_entry is not None:
                usage = TokenUsage(
                    input_tokens=cached_entry.input_tokens,
                    output_tokens=cached_entry.output_tokens,
                )
                return ReviewExecutionResult(
                    review_status=cached_entry.review_status,
                    summary=cached_entry.summary,
                    valid_findings=cached_entry.valid_findings,
                    unanchored_findings=cached_entry.unanchored_findings,
                    routing_decision=decision,
                    cache_status=CacheStatus.HIT,
                    provider=cached_entry.provider,
                    requested_model=decision.model_id,
                    actual_model=cached_entry.actual_model,
                    usage=usage,
                    cost=calculate_cost(decision.model_id, usage, self._pricing_cfg),
                    latency_ms=int((time.perf_counter() - start) * 1000),
                    skipped_files=prepared.skipped_files,
                )

        system_prompt = build_system_prompt()
        user_prompt = build_user_prompt(pr_diff, prepared)

        async def _run_tier(
            target_profile: ModelProfile,
        ) -> tuple[
            ValidatedReviewResult | None,
            TokenUsage,
            str,
            str | None,
            float | None,
            str | None,
        ]:
            if self._rate_limiter is not None:
                estimated_tokens = max(1, (len(system_prompt) + len(user_prompt)) // 4)
                rl_decision = self._rate_limiter.check_and_consume(
                    target_profile.model_id,
                    target_profile.limits,
                    estimated_tokens=estimated_tokens,
                )
                if not rl_decision.allowed:
                    reason = "QUOTA_EXHAUSTED" if rl_decision.quota_exhausted else "RATE_LIMITED"
                    return (
                        None,
                        TokenUsage(),
                        self._models_cfg.provider,
                        None,
                        None,
                        reason,
                    )

            try:
                resp = await self._provider.generate(
                    model=target_profile.model_id,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    max_output_tokens=target_profile.max_output_tokens,
                    timeout_seconds=target_profile.timeout_seconds,
                )
            except LLMProviderError as exc:
                return (
                    None,
                    TokenUsage(),
                    self._models_cfg.provider,
                    None,
                    None,
                    _map_provider_error(exc),
                )

            try:
                val = validate_llm_review_output(resp.content, pr_diff)
            except InvalidReviewOutputError:
                return (
                    None,
                    resp.usage,
                    resp.provider,
                    resp.actual_model,
                    resp.provider_cost_usd,
                    "INVALID_OUTPUT",
                )

            return (
                val,
                resp.usage,
                resp.provider,
                resp.actual_model,
                resp.provider_cost_usd,
                None,
            )

        (
            validated,
            total_usage,
            resp_provider,
            actual_model,
            provider_cost_usd,
            err_reason,
        ) = await _run_tier(profile)

        escalation_reason: str | None = None
        can_escalate = (
            decision.tier == ModelTier.SMALL
            and self._models_cfg.tiers.large.model_id != decision.model_id
        )
        if can_escalate:
            if err_reason == "INVALID_OUTPUT":
                escalation_reason = "INVALID_OUTPUT"
            elif validated is not None and any(
                rf.validation_status == "LOW_CONFIDENCE" for rf in validated.rejected_findings
            ):
                escalation_reason = "LOW_CONFIDENCE"

        if escalation_reason is not None:
            large_profile = self._models_cfg.tiers.large
            (
                esc_validated,
                esc_usage,
                esc_provider,
                esc_actual_model,
                esc_cost_usd,
                esc_err_reason,
            ) = await _run_tier(large_profile)
            total_usage = _combine_usage(total_usage, esc_usage)
            if esc_validated is not None or err_reason == "INVALID_OUTPUT":
                validated = esc_validated
                resp_provider = esc_provider
                actual_model = esc_actual_model
                provider_cost_usd = esc_cost_usd
                err_reason = esc_err_reason
                decision = decision.model_copy(
                    update={
                        "tier": ModelTier.LARGE,
                        "model_id": large_profile.model_id,
                        "route_reason": f"{decision.route_reason}+escalated:{escalation_reason}",
                    }
                )

        if validated is None:
            return ReviewExecutionResult(
                review_status=ReviewStatus.FAILED,
                summary=f"Review failed ({err_reason}).",
                routing_decision=decision,
                cache_status=cache_status,
                provider=resp_provider,
                requested_model=decision.model_id,
                actual_model=actual_model,
                usage=total_usage,
                cost=calculate_cost(
                    decision.model_id,
                    total_usage,
                    self._pricing_cfg,
                    provider_cost_usd=provider_cost_usd,
                ),
                latency_ms=int((time.perf_counter() - start) * 1000),
                failure_reason=err_reason,
                skipped_files=prepared.skipped_files,
            )

        final_status = ReviewStatus.PARTIAL if prepared.is_partial else validated.review_status
        if self._cache is not None and final_status in {
            ReviewStatus.COMPLETED,
            ReviewStatus.NO_ISSUES,
        }:
            self._cache.set(
                cache_inputs,
                CachedReviewEntry(
                    summary=validated.summary,
                    review_status=final_status,
                    valid_findings=validated.valid_findings,
                    unanchored_findings=validated.unanchored_findings,
                    model_id=decision.model_id,
                    actual_model=actual_model,
                    provider=resp_provider,
                    input_tokens=total_usage.input_tokens,
                    output_tokens=total_usage.output_tokens,
                ),
            )

        result = ReviewExecutionResult(
            review_status=final_status,
            summary=validated.summary,
            valid_findings=validated.valid_findings,
            unanchored_findings=validated.unanchored_findings,
            rejected_findings=validated.rejected_findings,
            routing_decision=decision,
            cache_status=cache_status,
            provider=resp_provider,
            requested_model=decision.model_id,
            actual_model=actual_model,
            usage=total_usage,
            cost=calculate_cost(
                decision.model_id,
                total_usage,
                self._pricing_cfg,
                provider_cost_usd=provider_cost_usd,
            ),
            latency_ms=int((time.perf_counter() - start) * 1000),
            skipped_files=prepared.skipped_files,
        )
        await self._emit_trace(pr_diff, result)
        if self._metrics is not None:
            self._metrics.record_review(result)
        return result

    async def _emit_trace(
        self,
        pr_diff: PullRequestDiff,
        result: ReviewExecutionResult,
    ) -> None:
        if self._trace_recorder is None:
            return
        event = TraceEvent(
            trace_id=str(uuid4()),
            repository=pr_diff.repository,
            pr_number=pr_diff.pr_number,
            execution_mode=result.provider,
            tier=result.routing_decision.tier.value,
            requested_model=result.requested_model,
            actual_model=result.actual_model,
            route_reason=result.routing_decision.route_reason,
            cache_status=result.cache_status.value,
            review_status=result.review_status.value,
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            actual_cost_usd=result.cost.actual_cost_usd,
            estimated_cost_usd=result.cost.estimated_equivalent_cost_usd,
            latency_ms=result.latency_ms,
            findings_count=len(result.valid_findings) + len(result.unanchored_findings),
            failure_reason=result.failure_reason,
            summary_preview=result.summary,
        )
        try:
            await self._trace_recorder.record_review_trace(event)
        except Exception:
            # Observability failures must never abort a completed code review.
            return
