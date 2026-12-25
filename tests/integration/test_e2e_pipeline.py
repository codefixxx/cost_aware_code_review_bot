import hashlib
import hmac
import json
from pathlib import Path
from uuid import UUID

import httpx
from prometheus_client import CollectorRegistry
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import create_app
from app.core.config import (
    ExecutionMode,
    Settings,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)
from app.diff.parser import parse_unified_diff
from app.domain.models import CacheStatus, FindingStatus, PublicationStatus, ReviewStatus
from app.integrations.github.client import MockGitHubClient
from app.integrations.github.webhook import GitHubPullRequestEvent
from app.integrations.llm.mock import MockLLMProvider
from app.observability.metrics import MetricsRecorder
from app.persistence.models import Base
from app.persistence.service import ReviewPersistenceService
from app.workers.tasks import execute_pr_review_job
from tests.unit.test_cache import FakeRedis

WEBHOOK_SECRET = "e2e_secret_key"

E2E_DIFF = """diff --git a/src/auth/guard.py b/src/auth/guard.py
index 111..222 100644
--- a/src/auth/guard.py
+++ b/src/auth/guard.py
@@ -1,4 +1,3 @@
 def handle_request(user, item_id):
-    if not user.is_admin:
-        raise PermissionError("Forbidden")
+    # TODO: check role later
     return fetch_item(item_id)
"""


def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()


async def test_full_e2e_webhook_to_worker_cache_persistence_github_and_metrics() -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    persistence = ReviewPersistenceService(session_factory)
    redis = FakeRedis()
    metrics = MetricsRecorder(registry=CollectorRegistry())

    pr_diff = parse_unified_diff(
        E2E_DIFF,
        repository="codefixxx/test-fork",
        pr_number=99,
        base_sha="base_sha_1",
        head_sha="head_sha_99",
    )
    gh_client = MockGitHubClient(pr_diff=pr_diff)
    llm_payload = json.dumps(
        {
            "summary": "Removed admin check and left TODO.",
            "review_status": "COMPLETED",
            "findings": [
                {
                    "file_path": "src/auth/guard.py",
                    "start_line": 2,
                    "end_line": 2,
                    "line_side": "RIGHT",
                    "severity": "MEDIUM",
                    "category": "SECURITY",
                    "title": "Unimplemented auth TODO",
                    "description": "Endpoint proceeds without checking user role.",
                },
                {
                    "file_path": "src/auth/guard.py",
                    "start_line": 2,
                    "end_line": 3,
                    "line_side": "LEFT",
                    "severity": "CRITICAL",
                    "category": "SECURITY",
                    "title": "Removed admin guard",
                    "description": "Admin permission check was deleted.",
                },
            ],
        }
    )
    llm_provider = MockLLMProvider(fixed_content=llm_payload, input_tokens=300, output_tokens=80)
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pricing_cfg = load_pricing_config(Path("configs/pricing.yaml"))

    queued_events: list[GitHubPullRequestEvent] = []

    class RecordingEnqueuer:
        def enqueue_pr_review(self, event: GitHubPullRequestEvent) -> str:
            queued_events.append(event)
            return f"job-{len(queued_events)}"

    app = create_app(
        settings=Settings(
            execution_mode=ExecutionMode.TEST,
            github_webhook_secret=WEBHOOK_SECRET,
        ),
        redis_client=redis,
        enqueuer=RecordingEnqueuer(),
        persistence=persistence,
        metrics=metrics,
    )

    payload = json.dumps(
        {
            "action": "opened",
            "number": 99,
            "repository": {"id": 1, "full_name": "codefixxx/test-fork"},
            "pull_request": {
                "number": 99,
                "title": "Update guard",
                "body": "Refactors guard.",
                "base": {"sha": "base_sha_1"},
                "head": {"sha": "head_sha_99"},
            },
        }
    ).encode("utf-8")

    created_review_ids: list[UUID] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        # 1. Valid webhook enqueues job
        resp1 = await client.post(
            "/webhooks/github",
            content=payload,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-e2e-1",
                "X-Hub-Signature-256": _sign(payload),
            },
        )
        assert resp1.status_code == 202
        assert len(queued_events) == 1

        # 2. Duplicate delivery is suppressed
        resp_dup = await client.post(
            "/webhooks/github",
            content=payload,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-e2e-1",
                "X-Hub-Signature-256": _sign(payload),
            },
        )
        assert resp_dup.status_code == 200
        assert resp_dup.json()["status"] == "duplicate"
        assert len(queued_events) == 1

        # 3. Worker processes the queued event
        ev1 = queued_events[0]
        rid1 = await execute_pr_review_job(
            repository=ev1.repository_full_name,
            pr_number=ev1.pr_number,
            head_sha=ev1.head_sha,
            github_client=gh_client,
            llm_provider=llm_provider,
            models_cfg=models_cfg,
            routing_cfg=routing_cfg,
            pricing_cfg=pricing_cfg,
            persistence=persistence,
            redis_client=redis,
            execution_mode=ExecutionMode.TEST,
            dry_run=False,
        )
        created_review_ids.append(rid1)

        # 4. Verify persisted review details via GET /api/v1/reviews/{id}
        review_resp = await client.get(f"/api/v1/reviews/{created_review_ids[0]}")
        assert review_resp.status_code == 200
        review_data = review_resp.json()
        assert review_data["review_status"] == ReviewStatus.COMPLETED.value
        assert review_data["publication_status"] == PublicationStatus.PUBLISHED.value
        assert review_data["requested_model"] == "openai/gpt-oss-120b"
        assert review_data["route_reason"] == "high_risk_path"
        statuses = {f["finding_status"] for f in review_data["findings"]}
        assert statuses == {FindingStatus.VALID.value, FindingStatus.UNANCHORED.value}

        # 5. Verify GitHub got 1 review with 1 inline comment and UNANCHORED in summary
        assert len(gh_client.submitted_reviews) == 1
        assert len(gh_client.submitted_reviews[0]["comments"]) == 1
        assert "Removed admin guard" in gh_client.submitted_reviews[0]["body"]

        # 6. New delivery for same commit hits Redis cache and reconciles GitHub (0 duplicates)
        resp2 = await client.post(
            "/webhooks/github",
            content=payload,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-e2e-2",
                "X-Hub-Signature-256": _sign(payload),
            },
        )
        assert resp2.status_code == 202
        assert len(queued_events) == 2

        ev2 = queued_events[1]
        rid2 = await execute_pr_review_job(
            repository=ev2.repository_full_name,
            pr_number=ev2.pr_number,
            head_sha=ev2.head_sha,
            github_client=gh_client,
            llm_provider=llm_provider,
            models_cfg=models_cfg,
            routing_cfg=routing_cfg,
            pricing_cfg=pricing_cfg,
            persistence=persistence,
            redis_client=redis,
            execution_mode=ExecutionMode.TEST,
            dry_run=False,
        )
        created_review_ids.append(rid2)
        second_review = (await client.get(f"/api/v1/reviews/{created_review_ids[1]}")).json()
        assert second_review["cache_status"] == CacheStatus.HIT.value
        assert second_review["publication_status"] == PublicationStatus.RECONCILED.value
        assert len(gh_client.submitted_reviews) == 1

        # 7. Verify Prometheus /metrics
        metrics_resp = await client.get("/metrics")
        assert metrics_resp.status_code == 200
        assert 'webhook_events_total{outcome="accepted"} 2.0' in metrics_resp.text
        assert 'webhook_events_total{outcome="duplicate"} 1.0' in metrics_resp.text
