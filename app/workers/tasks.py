import asyncio
from uuid import UUID

import redis as redis_lib

from app.cache.dedup import acquire_inflight_lock, release_inflight_lock
from app.cache.protocol import RedisClientProtocol
from app.cache.rate_limiter import RateLimitCoordinator
from app.cache.review_cache import ReviewCache
from app.core.config import (
    ExecutionMode,
    ModelsConfig,
    PricingConfig,
    RoutingConfig,
    Settings,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)
from app.domain.models import PublicationStatus, ReviewStatus
from app.integrations.github.client import GitHubClientProtocol, HttpGitHubClient, MockGitHubClient
from app.integrations.github.publisher import publish_review_safely
from app.integrations.github.webhook import GitHubPullRequestEvent
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.factory import build_llm_provider
from app.persistence.service import ReviewPersistenceService, create_session_factory
from app.reviewer.orchestrator import ReviewOrchestrator
from app.reviewer.prompts import PROMPT_VERSION, SCHEMA_VERSION
from app.workers.celery_app import celery_app


async def execute_pr_review_job(
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
    github_client: GitHubClientProtocol,
    llm_provider: LLMProvider,
    models_cfg: ModelsConfig,
    routing_cfg: RoutingConfig,
    pricing_cfg: PricingConfig,
    persistence: ReviewPersistenceService,
    redis_client: RedisClientProtocol | None = None,
    execution_mode: ExecutionMode = ExecutionMode.TEST,
    dry_run: bool = True,
) -> UUID:
    """Execute one PR review job end-to-end with inflight lock, persistence, and publication."""
    lock_acquired = True
    if redis_client is not None:
        lock_acquired = acquire_inflight_lock(redis_client, repository, pr_number, head_sha)

    review_id = persistence.create_queued_review(
        execution_mode=execution_mode,
        provider=models_cfg.provider,
        tier="pending",
        requested_model=models_cfg.tiers.small.model_id,
        route_reason="pending",
        routing_policy_version=routing_cfg.policy_version,
        prompt_version=PROMPT_VERSION,
        schema_version=SCHEMA_VERSION,
    )

    try:
        if not lock_acquired:
            return review_id

        pr_diff = await github_client.fetch_pull_request_diff(
            repository=repository,
            pr_number=pr_number,
        )
        cache = ReviewCache(redis_client) if redis_client is not None else None
        rate_limiter = RateLimitCoordinator(redis_client) if redis_client is not None else None

        orchestrator = ReviewOrchestrator(
            provider=llm_provider,
            models_cfg=models_cfg,
            routing_cfg=routing_cfg,
            pricing_cfg=pricing_cfg,
            cache=cache,
            rate_limiter=rate_limiter,
        )
        result = await orchestrator.review_pr(pr_diff)

        pub_status = PublicationStatus.NOT_APPLICABLE
        if result.review_status != ReviewStatus.FAILED:
            pub_res = await publish_review_safely(
                github_client,
                repository=repository,
                pr_number=pr_number,
                head_sha=head_sha,
                result=result,
                dry_run=dry_run,
            )
            pub_status = pub_res.publication_status

        persistence.save_review_outcome(
            review_id=review_id,
            result=result,
            publication_status=pub_status,
        )
        return review_id
    finally:
        if redis_client is not None and lock_acquired:
            release_inflight_lock(redis_client, repository, pr_number, head_sha)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="process_pr_review",
    bind=True,
    max_retries=2,
    default_retry_delay=15,
)
def process_pr_review_task(
    self: object,
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
) -> str:
    """Celery task entrypoint bridging sync worker to async review execution."""
    settings = Settings()
    models_cfg = load_models_config(settings.models_config_path)
    routing_cfg = load_routing_config(settings.routing_config_path)
    pricing_cfg = load_pricing_config(settings.pricing_config_path)
    llm_provider = build_llm_provider(settings, models_cfg)

    gh_token = settings.github_pat.get_secret_value() if settings.github_pat else None
    github_client: GitHubClientProtocol = (
        HttpGitHubClient(token=gh_token) if gh_token else MockGitHubClient()
    )
    persistence = ReviewPersistenceService(create_session_factory(settings.database_url))
    redis_client: RedisClientProtocol = redis_lib.Redis.from_url(
        settings.redis_url,
        decode_responses=True,
    )

    review_id = asyncio.run(
        execute_pr_review_job(
            repository=repository,
            pr_number=pr_number,
            head_sha=head_sha,
            github_client=github_client,
            llm_provider=llm_provider,
            models_cfg=models_cfg,
            routing_cfg=routing_cfg,
            pricing_cfg=pricing_cfg,
            persistence=persistence,
            redis_client=redis_client,
            execution_mode=settings.execution_mode,
            dry_run=settings.github_dry_run,
        )
    )
    return str(review_id)


class CeleryReviewEnqueuer:
    """Dispatches PR review jobs to Celery."""

    def enqueue_pr_review(self, event: GitHubPullRequestEvent) -> str:
        async_result = process_pr_review_task.delay(
            repository=event.repository_full_name,
            pr_number=event.pr_number,
            head_sha=event.head_sha,
        )
        return str(async_result.id)
