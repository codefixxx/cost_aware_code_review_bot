from pathlib import Path

from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry

from app.api.main import create_app
from app.core.config import (
    ExecutionMode,
    Settings,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)
from app.diff.parser import parse_unified_diff
from app.integrations.llm.mock import MockLLMProvider
from app.observability.metrics import MetricsRecorder
from app.reviewer.orchestrator import ReviewOrchestrator


async def test_metrics_recorder_tracks_reviews_tokens_and_enforces_low_cardinality() -> None:
    registry = CollectorRegistry()
    metrics = MetricsRecorder(registry=registry)

    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pricing_cfg = load_pricing_config(Path("configs/pricing.yaml"))

    orchestrator = ReviewOrchestrator(
        provider=MockLLMProvider(input_tokens=200, output_tokens=40),
        models_cfg=models_cfg,
        routing_cfg=routing_cfg,
        pricing_cfg=pricing_cfg,
        metrics=metrics,
    )
    pr_diff = parse_unified_diff(
        "diff --git a/a.py b/a.py\nindex 111..222 100644\n"
        "--- a/a.py\n+++ a/a.py\n@@ -1 +1 @@\n-x=1\n+x=2\n",
        repository="secret-org/private-repo",
        pr_number=98765,
    )
    await orchestrator.review_pr(pr_diff)

    output = metrics.render_latest().decode("utf-8")
    assert "reviews_total" in output
    assert "tokens_total" in output
    assert "cache_events_total" in output
    assert "review_duration_seconds" in output
    assert 'model="openai/gpt-oss-20b"' in output
    # High-cardinality identifiers must NEVER appear in Prometheus metrics
    assert "secret-org/private-repo" not in output
    assert "98765" not in output


def test_metrics_endpoint_exposes_prometheus_format() -> None:
    registry = CollectorRegistry()
    metrics = MetricsRecorder(registry=registry)
    metrics.record_webhook("accepted")

    app = create_app(
        settings=Settings(execution_mode=ExecutionMode.TEST),
        metrics=metrics,
    )
    client = TestClient(app)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "text/plain" in resp.headers["content-type"]
    assert "webhook_events_total" in resp.text
    assert 'outcome="accepted"' in resp.text

    replay = client.post(
        "/api/v1/replays",
        json={
            "case_id": "m-1",
            "repository": "org/repo",
            "diff_text": (
                "diff --git a/a.py b/a.py\nindex 111..222 100644\n"
                "--- a/a.py\n+++ a/a.py\n@@ -1 +1 @@\n-x=1\n+x=2\n"
            ),
        },
    )
    assert replay.status_code == 200
    metrics_after = client.get("/metrics").text
    assert "reviews_total" in metrics_after
    assert 'model="openai/gpt-oss-20b"' in metrics_after
