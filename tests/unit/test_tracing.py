import json
from pathlib import Path

import httpx
import respx

from app.core.config import (
    ExecutionMode,
    Settings,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)
from app.diff.parser import parse_unified_diff
from app.integrations.llm.mock import MockLLMProvider
from app.observability.redaction import redact_secrets
from app.observability.tracing import (
    LangfuseTraceRecorder,
    NoOpTraceRecorder,
    TraceEvent,
    build_trace_recorder,
)
from app.reviewer.orchestrator import ReviewOrchestrator


def test_redact_secrets_masks_api_keys_and_bearer_tokens() -> None:
    raw = (
        "Authorization: Bearer super_secret_token_abc\n"
        "GROQ_API_KEY=gsk_1234567890abcdef1234\n"
        "GITHUB_PAT=ghp_abcdef1234567890abcd\n"
        "FINE=github_pat_12345_secret\n"
        "WH=whsec_9876543210\n"
    )
    cleaned = redact_secrets(raw)
    assert "super_secret_token_abc" not in cleaned
    assert "gsk_1234567890abcdef1234" not in cleaned
    assert "ghp_abcdef1234567890abcd" not in cleaned
    assert "github_pat_12345_secret" not in cleaned
    assert "whsec_9876543210" not in cleaned
    assert "[REDACTED]" in cleaned


def test_build_trace_recorder_returns_noop_in_test_or_unconfigured() -> None:
    test_recorder = build_trace_recorder(
        Settings(
            execution_mode=ExecutionMode.TEST,
            langfuse_public_key="pk-lf-123",
            langfuse_secret_key="sk-lf-456",
        )
    )
    assert isinstance(test_recorder, NoOpTraceRecorder)

    unconfigured = build_trace_recorder(
        Settings(
            execution_mode=ExecutionMode.LIVE,
            groq_api_key="gsk_live_key",
            langfuse_public_key=None,
            langfuse_secret_key=None,
        )
    )
    assert isinstance(unconfigured, NoOpTraceRecorder)

    configured = build_trace_recorder(
        Settings(
            execution_mode=ExecutionMode.LIVE,
            groq_api_key="gsk_live_key",
            langfuse_public_key="pk-lf-123",
            langfuse_secret_key="sk-lf-456",
        )
    )
    assert isinstance(configured, LangfuseTraceRecorder)


@respx.mock
async def test_langfuse_trace_recorder_posts_redacted_trace_and_generation() -> None:
    route = respx.post("https://cloud.langfuse.com/api/public/ingestion").mock(
        return_value=httpx.Response(207, json={"successes": [{"id": "1"}], "errors": []})
    )
    recorder = LangfuseTraceRecorder(
        public_key="pk-lf-test",
        secret_key="sk-lf-test",
        host="https://cloud.langfuse.com",
    )
    event = TraceEvent(
        trace_id="trace-001",
        repository="org/repo",
        pr_number=7,
        execution_mode="LIVE",
        tier="small",
        requested_model="openai/gpt-oss-20b",
        actual_model="openai/gpt-oss-20b",
        route_reason="small_low_risk",
        cache_status="MISS",
        review_status="NO_ISSUES",
        input_tokens=150,
        output_tokens=20,
        actual_cost_usd=0.0,
        estimated_cost_usd=None,
        latency_ms=420,
        findings_count=0,
        summary_preview="Clean PR; token gsk_secret_value_should_not_leak",
    )
    await recorder.record_review_trace(event)

    assert route.called
    sent = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert len(sent["batch"]) == 2
    assert sent["batch"][0]["type"] == "trace-create"
    assert sent["batch"][1]["type"] == "generation-create"
    serialized = json.dumps(sent)
    assert "gsk_secret_value_should_not_leak" not in serialized
    assert "[REDACTED]" in serialized


async def test_orchestrator_emits_trace_even_with_noop_or_failing_recorder() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pricing_cfg = load_pricing_config(Path("configs/pricing.yaml"))
    recorder = NoOpTraceRecorder()

    orchestrator = ReviewOrchestrator(
        provider=MockLLMProvider(),
        models_cfg=models_cfg,
        routing_cfg=routing_cfg,
        pricing_cfg=pricing_cfg,
        trace_recorder=recorder,
    )
    pr_diff = parse_unified_diff(
        "diff --git a/a.py b/a.py\nindex 111..222 100644\n"
        "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x=1\n+x=2\n",
        repository="org/repo",
        pr_number=1,
    )
    res = await orchestrator.review_pr(pr_diff)
    assert res.review_status.value == "NO_ISSUES"
    assert len(recorder.events) == 1
    assert recorder.events[0].requested_model == "openai/gpt-oss-20b"
