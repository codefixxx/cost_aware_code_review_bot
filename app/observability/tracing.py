from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

import httpx
from pydantic import BaseModel

from app.core.config import ExecutionMode, Settings
from app.observability.redaction import redact_secrets


class TraceEvent(BaseModel):
    """Structured LLM review trace payload (never contains raw secrets or full source)."""

    trace_id: str
    repository: str
    pr_number: int | None = None
    execution_mode: str
    tier: str
    requested_model: str
    actual_model: str | None = None
    route_reason: str
    cache_status: str
    review_status: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    actual_cost_usd: float | None = None
    estimated_cost_usd: float | None = None
    latency_ms: int = 0
    findings_count: int = 0
    failure_reason: str | None = None
    summary_preview: str = ""


class TraceRecorderProtocol(Protocol):
    """Interface for LLM observability trace recorders."""

    async def record_review_trace(self, event: TraceEvent) -> None:
        ...


class NoOpTraceRecorder:
    """In-memory / no-op trace recorder for TEST mode or unconfigured environments."""

    def __init__(self) -> None:
        self.events: list[TraceEvent] = []

    async def record_review_trace(self, event: TraceEvent) -> None:
        self.events.append(event)


class LangfuseTraceRecorder:
    """HTTP ingestion adapter for Langfuse traces and generations."""

    def __init__(
        self,
        *,
        public_key: str,
        secret_key: str,
        host: str = "https://cloud.langfuse.com",
        timeout_seconds: float = 5.0,
    ) -> None:
        self._public_key = public_key
        self._secret_key = secret_key
        self._host = host.rstrip("/")
        self._timeout = timeout_seconds

    async def record_review_trace(self, event: TraceEvent) -> None:
        now_iso = datetime.now(UTC).isoformat()
        gen_id = str(uuid4())
        safe_summary = redact_secrets(event.summary_preview[:500])

        metadata: dict[str, Any] = {
            "repository": event.repository,
            "pr_number": event.pr_number,
            "execution_mode": event.execution_mode,
            "tier": event.tier,
            "route_reason": event.route_reason,
            "cache_status": event.cache_status,
            "review_status": event.review_status,
            "actual_cost_usd": event.actual_cost_usd,
            "estimated_cost_usd": event.estimated_cost_usd,
            "findings_count": event.findings_count,
            "failure_reason": event.failure_reason,
        }

        usage: dict[str, int] = {}
        if event.input_tokens is not None:
            usage["input"] = event.input_tokens
        if event.output_tokens is not None:
            usage["output"] = event.output_tokens

        batch = [
            {
                "id": str(uuid4()),
                "timestamp": now_iso,
                "type": "trace-create",
                "body": {
                    "id": event.trace_id,
                    "name": "pr-code-review",
                    "metadata": metadata,
                    "output": {"summary": safe_summary},
                },
            },
            {
                "id": str(uuid4()),
                "timestamp": now_iso,
                "type": "generation-create",
                "body": {
                    "id": gen_id,
                    "traceId": event.trace_id,
                    "name": "llm-review-generation",
                    "model": event.actual_model or event.requested_model,
                    "metadata": {
                        "requested_model": event.requested_model,
                        "latency_ms": event.latency_ms,
                    },
                    "usage": usage or None,
                    "output": safe_summary,
                },
            },
        ]

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            await client.post(
                f"{self._host}/api/public/ingestion",
                auth=(self._public_key, self._secret_key),
                json={"batch": batch},
            )


def build_trace_recorder(settings: Settings) -> TraceRecorderProtocol:
    """Return NoOpTraceRecorder in TEST mode or when Langfuse keys are missing."""
    if settings.execution_mode == ExecutionMode.TEST:
        return NoOpTraceRecorder()

    pub = settings.langfuse_public_key
    sec = settings.langfuse_secret_key.get_secret_value() if settings.langfuse_secret_key else ""
    if not pub or not sec.strip():
        return NoOpTraceRecorder()

    return LangfuseTraceRecorder(
        public_key=pub,
        secret_key=sec,
        host=settings.langfuse_host,
    )
