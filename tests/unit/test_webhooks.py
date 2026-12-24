import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.core.config import ExecutionMode, Settings
from app.integrations.github.webhook import GitHubPullRequestEvent, verify_github_signature
from tests.unit.test_cache import FakeRedis

WEBHOOK_SECRET = "test_webhook_secret_123"


def _sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _pr_payload(action: str = "opened", pr_number: int = 7) -> bytes:
    data = {
        "action": action,
        "number": pr_number,
        "installation": {"id": 999},
        "repository": {
            "id": 123456,
            "full_name": "codefixxx/cost_aware_code_review_bot",
        },
        "pull_request": {
            "number": pr_number,
            "title": "Fix off-by-one bug",
            "body": "Fixes loop boundary.",
            "base": {"sha": "base_sha_111"},
            "head": {"sha": "head_sha_222"},
        },
    }
    return json.dumps(data).encode("utf-8")


class RecordingEnqueuer:
    def __init__(self) -> None:
        self.events: list[GitHubPullRequestEvent] = []

    def enqueue_pr_review(self, event: GitHubPullRequestEvent) -> str:
        self.events.append(event)
        return f"job-{len(self.events)}"


def _build_client(
    *,
    secret: str | None = WEBHOOK_SECRET,
    ready_check: bool = True,
) -> tuple[TestClient, RecordingEnqueuer]:
    settings = Settings(
        execution_mode=ExecutionMode.TEST,
        github_webhook_secret=secret,
    )
    enqueuer = RecordingEnqueuer()
    redis = FakeRedis(fail_all=not ready_check)
    app = create_app(
        settings=settings,
        redis_client=redis,
        enqueuer=enqueuer,
        readiness_probe=lambda: ready_check,
    )
    return TestClient(app), enqueuer


def test_verify_github_signature_constant_time() -> None:
    body = b'{"hello":"world"}'
    sig = _sign(body)
    assert verify_github_signature(body, sig, WEBHOOK_SECRET) is True
    assert verify_github_signature(body, "sha256=deadbeef", WEBHOOK_SECRET) is False
    assert verify_github_signature(body, None, WEBHOOK_SECRET) is False
    assert verify_github_signature(body, "md5=abc", WEBHOOK_SECRET) is False


def test_health_live_and_ready_endpoints() -> None:
    client, _ = _build_client(ready_check=True)
    live = client.get("/health/live")
    ready = client.get("/health/ready")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"

    unhealthy_client, _ = _build_client(ready_check=False)
    not_ready = unhealthy_client.get("/health/ready")
    assert not_ready.status_code == 503


def test_valid_signed_pr_webhook_accepted_and_enqueued() -> None:
    client, enqueuer = _build_client()
    body = _pr_payload(action="opened", pr_number=42)

    resp = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-100",
            "X-Hub-Signature-256": _sign(body),
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "accepted"
    assert resp.json()["job_id"] == "job-1"
    assert len(enqueuer.events) == 1
    assert enqueuer.events[0].pr_number == 42
    assert enqueuer.events[0].head_sha == "head_sha_222"


def test_invalid_or_missing_signature_rejected_with_401() -> None:
    client, enqueuer = _build_client()
    body = _pr_payload()

    bad_sig = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-101",
            "X-Hub-Signature-256": "sha256=0000",
        },
    )
    missing_sig = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-102",
        },
    )
    assert bad_sig.status_code == 401
    assert missing_sig.status_code == 401
    assert len(enqueuer.events) == 0


def test_duplicate_delivery_is_suppressed_without_enqueuing_second_job() -> None:
    client, enqueuer = _build_client()
    body = _pr_payload(action="synchronize", pr_number=5)
    headers = {
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "deliv-dup-1",
        "X-Hub-Signature-256": _sign(body),
    }

    first = client.post("/webhooks/github", content=body, headers=headers)
    second = client.post("/webhooks/github", content=body, headers=headers)

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(enqueuer.events) == 1


def test_unsupported_event_or_action_ignored_safely() -> None:
    client, enqueuer = _build_client()

    ping_body = b'{"zen":"Keep it logically awesome."}'
    ping_resp = client.post(
        "/webhooks/github",
        content=ping_body,
        headers={
            "X-GitHub-Event": "ping",
            "X-GitHub-Delivery": "deliv-ping",
            "X-Hub-Signature-256": _sign(ping_body),
        },
    )
    closed_body = _pr_payload(action="closed")
    closed_resp = client.post(
        "/webhooks/github",
        content=closed_body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-closed",
            "X-Hub-Signature-256": _sign(closed_body),
        },
    )

    assert ping_resp.status_code == 200
    assert ping_resp.json()["status"] == "ignored"
    assert closed_resp.status_code == 200
    assert closed_resp.json()["status"] == "ignored"
    assert len(enqueuer.events) == 0


def test_missing_webhook_secret_fails_closed_with_503() -> None:
    client, enqueuer = _build_client(secret=None)
    body = _pr_payload()
    resp = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-nosecret",
            "X-Hub-Signature-256": _sign(body),
        },
    )
    assert resp.status_code == 503
    assert len(enqueuer.events) == 0
