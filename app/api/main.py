from collections.abc import Callable
from typing import Any, Protocol

from fastapi import FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError

from app.cache.dedup import claim_webhook_delivery
from app.cache.protocol import RedisClientProtocol
from app.core.config import Settings
from app.integrations.github.webhook import (
    SUPPORTED_PR_ACTIONS,
    GitHubPullRequestEvent,
    parse_pull_request_event,
    verify_github_signature,
)


class ReviewTaskEnqueuer(Protocol):
    """Abstraction for enqueuing asynchronous PR review tasks."""

    def enqueue_pr_review(self, event: GitHubPullRequestEvent) -> str:
        ...


class NoOpEnqueuer:
    """Fallback enqueuer when background queue is not wired."""

    def enqueue_pr_review(self, event: GitHubPullRequestEvent) -> str:
        return f"noop-{event.delivery_id}"


def create_app(
    *,
    settings: Settings | None = None,
    redis_client: RedisClientProtocol | None = None,
    enqueuer: ReviewTaskEnqueuer | None = None,
    readiness_probe: Callable[[], bool] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    active_settings = settings or Settings()
    active_enqueuer: ReviewTaskEnqueuer = enqueuer or NoOpEnqueuer()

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
                return JSONResponse(
                    status_code=status.HTTP_200_OK,
                    content={"status": "duplicate", "delivery_id": x_github_delivery},
                )

        job_id = active_enqueuer.enqueue_pr_review(event)
        payload: dict[str, Any] = {
            "status": "accepted",
            "delivery_id": x_github_delivery,
            "job_id": job_id,
        }
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=payload)

    return app
