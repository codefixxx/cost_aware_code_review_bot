import os
from collections.abc import Callable
from typing import Any, Protocol
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from redis.exceptions import RedisError

from app.cache.dedup import claim_webhook_delivery
from app.cache.protocol import RedisClientProtocol
from app.core.config import (
    Settings,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)
from app.diff.parser import parse_unified_diff
from app.domain.models import PublicationStatus
from app.integrations.github.webhook import (
    SUPPORTED_PR_ACTIONS,
    GitHubPullRequestEvent,
    parse_pull_request_event,
    verify_github_signature,
)
from app.integrations.llm.factory import build_llm_provider
from app.observability.metrics import MetricsRecorder
from app.observability.tracing import build_trace_recorder
from app.persistence.service import ReviewPersistenceService, create_session_factory
from app.reviewer.orchestrator import ReviewOrchestrator
from app.reviewer.prompts import PROMPT_VERSION, SCHEMA_VERSION


class ReviewTaskEnqueuer(Protocol):
    """Abstraction for enqueuing asynchronous PR review tasks."""

    def enqueue_pr_review(self, event: GitHubPullRequestEvent) -> str:
        ...


class NoOpEnqueuer:
    """Fallback enqueuer when background queue is not wired."""

    def enqueue_pr_review(self, event: GitHubPullRequestEvent) -> str:
        return f"noop-{event.delivery_id}"


class ReplayRequest(BaseModel):
    """Request body for offline diff replay."""

    case_id: str = Field(min_length=1, max_length=128)
    repository: str = Field(default="local/replay", min_length=1)
    diff_text: str = Field(min_length=1, max_length=500_000)


def create_app(
    *,
    settings: Settings | None = None,
    redis_client: RedisClientProtocol | None = None,
    enqueuer: ReviewTaskEnqueuer | None = None,
    persistence: ReviewPersistenceService | None = None,
    metrics: MetricsRecorder | None = None,
    readiness_probe: Callable[[], bool] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    active_settings = settings or Settings()
    active_enqueuer: ReviewTaskEnqueuer = enqueuer or NoOpEnqueuer()
    active_metrics = metrics or MetricsRecorder()
    active_persistence = persistence
    if active_persistence is None and os.getenv("AUTO_WIRE_DB", "").lower() == "true":
        active_persistence = ReviewPersistenceService(
            create_session_factory(active_settings.database_url)
        )

    app = FastAPI(title="Cost-Aware Code Review Bot", version="0.1.0")

    @app.get("/health/live")
    def health_live() -> dict[str, str]:
        return {"status": "ok", "mode": active_settings.execution_mode.value}

    @app.get("/health/ready")
    def health_ready(response: Response) -> dict[str, str]:
        is_ready = readiness_probe() if readiness_probe is not None else True
        if not is_ready:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "degraded"}
        return {"status": "ready"}

    @app.get("/metrics")
    def prometheus_metrics() -> Response:
        return Response(
            content=active_metrics.render_latest(),
            media_type=active_metrics.content_type,
        )

    @app.post("/webhooks/github")
    async def github_webhook(
        request: Request,
        x_github_event: str | None = Header(default=None),
        x_github_delivery: str | None = Header(default=None),
        x_hub_signature_256: str | None = Header(default=None),
    ) -> JSONResponse:
        if active_settings.github_webhook_secret is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Webhook secret is not configured.",
            )

        raw_body = await request.body()
        secret_value = active_settings.github_webhook_secret.get_secret_value()
        if not verify_github_signature(raw_body, x_hub_signature_256, secret_value):
            active_metrics.record_webhook("rejected")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook signature.",
            )

        if not x_github_event or not x_github_delivery:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing required X-GitHub-Event or X-GitHub-Delivery header.",
            )

        if x_github_event != "pull_request":
            active_metrics.record_webhook("ignored")
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"status": "ignored", "reason": f"unsupported_event:{x_github_event}"},
            )

        try:
            event = parse_pull_request_event(delivery_id=x_github_delivery, raw_body=raw_body)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Malformed pull_request payload: {exc}",
            ) from exc

        if event.action not in SUPPORTED_PR_ACTIONS:
            active_metrics.record_webhook("ignored")
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"status": "ignored", "reason": f"unsupported_action:{event.action}"},
            )

        if redis_client is not None:
            try:
                claimed = claim_webhook_delivery(redis_client, x_github_delivery)
            except RedisError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Idempotency store unavailable.",
                ) from exc
            if not claimed:
                active_metrics.record_webhook("duplicate")
                return JSONResponse(
                    status_code=status.HTTP_200_OK,
                    content={"status": "duplicate", "delivery_id": x_github_delivery},
                )

        job_id = active_enqueuer.enqueue_pr_review(event)
        active_metrics.record_webhook("accepted")
        payload: dict[str, Any] = {
            "status": "accepted",
            "delivery_id": x_github_delivery,
            "job_id": job_id,
        }
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=payload)

    @app.post("/api/v1/replays")
    async def submit_replay(body: ReplayRequest) -> dict[str, Any]:
        models_cfg = load_models_config(active_settings.models_config_path)
        routing_cfg = load_routing_config(active_settings.routing_config_path)
        pricing_cfg = load_pricing_config(active_settings.pricing_config_path)
        provider = build_llm_provider(active_settings, models_cfg)

        try:
            pr_diff = parse_unified_diff(body.diff_text, repository=body.repository)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

        orchestrator = ReviewOrchestrator(
            provider=provider,
            models_cfg=models_cfg,
            routing_cfg=routing_cfg,
            pricing_cfg=pricing_cfg,
            trace_recorder=build_trace_recorder(active_settings),
            metrics=active_metrics,
        )
        result = await orchestrator.review_pr(pr_diff)

        review_id_str: str | None = None
        if active_persistence is not None:
            review_id = active_persistence.create_queued_review(
                execution_mode=active_settings.execution_mode,
                provider=result.provider,
                tier=result.routing_decision.tier.value,
                requested_model=result.requested_model,
                route_reason=result.routing_decision.route_reason,
                routing_policy_version=result.routing_decision.policy_version,
                prompt_version=PROMPT_VERSION,
                schema_version=SCHEMA_VERSION,
                dataset_case_id=body.case_id,
            )
            active_persistence.save_review_outcome(
                review_id=review_id,
                result=result,
                publication_status=PublicationStatus.NOT_APPLICABLE,
            )
            review_id_str = str(review_id)

        return {
            "review_id": review_id_str,
            "case_id": body.case_id,
            "review_status": result.review_status.value,
            "model_id": result.actual_model or result.requested_model,
            "route_reason": result.routing_decision.route_reason,
            "valid_findings_count": len(result.valid_findings),
            "unanchored_findings_count": len(result.unanchored_findings),
        }

    @app.get("/api/v1/reviews/{review_id}")
    def get_review(review_id: UUID) -> dict[str, Any]:
        if active_persistence is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Persistence service is not configured.",
            )
        detail = active_persistence.get_review_details(review_id)
        if detail is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Review '{review_id}' not found.",
            )
        return detail.model_dump(mode="json")

    return app
