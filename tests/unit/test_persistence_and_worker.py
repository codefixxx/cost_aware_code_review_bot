from pathlib import Path

from fastapi.testclient import TestClient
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
from app.domain.models import (
    FindingStatus,
    PublicationStatus,
    ReviewStatus,
)
from app.integrations.github.client import MockGitHubClient
from app.integrations.llm.mock import MockLLMProvider
from app.persistence.models import Base
from app.persistence.service import ReviewPersistenceService
from app.workers.tasks import execute_pr_review_job
from tests.unit.test_cache import FakeRedis

SAMPLE_DIFF = """diff --git a/src/calc.py b/src/calc.py
index 111..222 100644
--- a/src/calc.py
+++ b/src/calc.py
@@ -10,2 +10,3 @@
 def divide(a, b):
+    # check divisor
     return a / b
"""


def _in_memory_session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def test_persistence_enforces_unique_webhook_delivery_and_saves_review_findings() -> None:
    session_factory = _in_memory_session_factory()
    svc = ReviewPersistenceService(session_factory)

    d1, is_new1 = svc.record_webhook_delivery(
        delivery_id="deliv-unique-1",
        event_type="pull_request",
        payload_digest="a" * 64,
    )
    d2, is_new2 = svc.record_webhook_delivery(
        delivery_id="deliv-unique-1",
        event_type="pull_request",
        payload_digest="a" * 64,
    )
    assert is_new1 is True
    assert is_new2 is False
    assert d1.id == d2.id

    review_id = svc.create_queued_review(
        execution_mode=ExecutionMode.TEST,
        provider="mock",
        tier="small",
        requested_model="openai/gpt-oss-20b",
        route_reason="small_low_risk",
        routing_policy_version="routing-v1",
        prompt_version="prompt-v3",
        schema_version="schema-v1",
        dataset_case_id="case-001",
    )
    detail = svc.get_review_details(review_id)
    assert detail is not None
    assert detail.review_status == ReviewStatus.QUEUED


async def test_execute_pr_review_job_end_to_end_persists_and_publishes() -> None:
    session_factory = _in_memory_session_factory()
    svc = ReviewPersistenceService(session_factory)
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pricing_cfg = load_pricing_config(Path("configs/pricing.yaml"))

    pr_diff = parse_unified_diff(
        SAMPLE_DIFF,
        repository="org/repo",
        pr_number=7,
        base_sha="base1",
        head_sha="head2",
    )
    gh_client = MockGitHubClient(pr_diff=pr_diff)
    llm_payload = (
        '{"summary":"Found division by zero.","review_status":"COMPLETED","findings":['
        '{"file_path":"src/calc.py","start_line":11,"end_line":12,"line_side":"RIGHT",'
        '"severity":"HIGH","category":"RUNTIME","title":"Div zero",'
        '"description":"Divisor may be zero."}]}'
    )
    llm_provider = MockLLMProvider(fixed_content=llm_payload)
    redis = FakeRedis()

    review_id = await execute_pr_review_job(
        repository="org/repo",
        pr_number=7,
        head_sha="head2",
        github_client=gh_client,
        llm_provider=llm_provider,
        models_cfg=models_cfg,
        routing_cfg=routing_cfg,
        pricing_cfg=pricing_cfg,
        persistence=svc,
        redis_client=redis,
        execution_mode=ExecutionMode.TEST,
        dry_run=False,
    )

    detail = svc.get_review_details(review_id)
    assert detail is not None
    assert detail.review_status == ReviewStatus.COMPLETED
    assert detail.publication_status == PublicationStatus.PUBLISHED
    assert len(detail.findings) == 1
    assert detail.findings[0].finding_status == FindingStatus.VALID
    assert len(gh_client.submitted_reviews) == 1


def test_replay_and_get_review_api_endpoints() -> None:
    session_factory = _in_memory_session_factory()
    svc = ReviewPersistenceService(session_factory)
    app = create_app(
        settings=Settings(execution_mode=ExecutionMode.TEST),
        persistence=svc,
    )
    client = TestClient(app)

    resp = client.post(
        "/api/v1/replays",
        json={
            "case_id": "replay-001",
            "repository": "org/repo",
            "diff_text": SAMPLE_DIFF,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    review_id = body["review_id"]
    assert body["review_status"] == "NO_ISSUES"

    get_resp = client.get(f"/api/v1/reviews/{review_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["review_id"] == review_id
    assert get_resp.json()["review_status"] == "NO_ISSUES"
