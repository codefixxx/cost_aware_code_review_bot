from typing import TYPE_CHECKING

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

if TYPE_CHECKING:
    from app.reviewer.orchestrator import ReviewExecutionResult


class MetricsRecorder:
    """Low-cardinality Prometheus metrics recorder for API and worker processes."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self._registry = registry or CollectorRegistry()

        self.reviews_total = Counter(
            "reviews_total",
            "Total PR reviews processed by status, tier, model, and route reason.",
            ["status", "tier", "model", "route_reason"],
            registry=self._registry,
        )
        self.review_duration_seconds = Histogram(
            "review_duration_seconds",
            "End-to-end PR review latency in seconds.",
            ["tier"],
            registry=self._registry,
        )
        self.provider_requests_total = Counter(
            "provider_requests_total",
            "Total LLM provider requests by provider, model, and outcome.",
            ["provider", "model", "outcome"],
            registry=self._registry,
        )
        self.cache_events_total = Counter(
            "cache_events_total",
            "Redis review cache outcomes (HIT, MISS, BYPASS, ERROR).",
            ["outcome"],
            registry=self._registry,
        )
        self.tokens_total = Counter(
            "tokens_total",
            "LLM token consumption by model and direction (input/output).",
            ["model", "direction"],
            registry=self._registry,
        )
        self.webhook_events_total = Counter(
            "webhook_events_total",
            "GitHub webhook outcomes (accepted, duplicate, ignored, rejected).",
            ["outcome"],
            registry=self._registry,
        )

    def record_webhook(self, outcome: str) -> None:
        """Increment webhook outcome counter."""
        self.webhook_events_total.labels(outcome=outcome).inc()

    def record_review(self, result: "ReviewExecutionResult") -> None:
        """Record low-cardinality operational and token metrics for a completed review."""
        model = result.actual_model or result.requested_model
        tier = result.routing_decision.tier.value

        self.reviews_total.labels(
            status=result.review_status.value,
            tier=tier,
            model=model,
            route_reason=result.routing_decision.route_reason,
        ).inc()

        self.review_duration_seconds.labels(tier=tier).observe(result.latency_ms / 1000.0)
        self.cache_events_total.labels(outcome=result.cache_status.value).inc()

        if result.cache_status.value != "HIT":
            outcome = result.failure_reason or "success"
            self.provider_requests_total.labels(
                provider=result.provider,
                model=model,
                outcome=outcome,
            ).inc()

        if result.usage.input_tokens is not None:
            self.tokens_total.labels(model=model, direction="input").inc(result.usage.input_tokens)
        if result.usage.output_tokens is not None:
            self.tokens_total.labels(model=model, direction="output").inc(
                result.usage.output_tokens
            )

    def render_latest(self) -> bytes:
        """Render Prometheus exposition text."""
        return generate_latest(self._registry)

    @property
    def content_type(self) -> str:
        return CONTENT_TYPE_LATEST
