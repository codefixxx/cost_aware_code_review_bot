import hashlib
import hmac
import json
from typing import Any

from pydantic import BaseModel, Field

SUPPORTED_PR_ACTIONS = frozenset({"opened", "synchronize", "reopened"})


class GitHubPullRequestEvent(BaseModel):
    """Normalized GitHub pull_request webhook event."""

    delivery_id: str = Field(min_length=1)
    action: str = Field(min_length=1)
    repository_id: int
    repository_full_name: str = Field(min_length=1)
    installation_id: int | None = None
    pr_number: int = Field(ge=1)
    base_sha: str = Field(min_length=1)
    head_sha: str = Field(min_length=1)
    title: str | None = None
    description: str | None = None
    payload_digest: str = Field(min_length=64, max_length=64)


def verify_github_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Verify GitHub X-Hub-Signature-256 header using constant-time HMAC comparison."""
    if not signature_header or not signature_header.startswith("sha256=") or not secret:
        return False

    expected_digest = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    expected_header = f"sha256={expected_digest}"
    return hmac.compare_digest(expected_header, signature_header)


def parse_pull_request_event(
    *,
    delivery_id: str,
    raw_body: bytes,
) -> GitHubPullRequestEvent:
    """Parse raw GitHub pull_request webhook JSON into a typed domain event."""
    data: Any = json.loads(raw_body.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Webhook payload must be a JSON object.")

    repo = data.get("repository") or {}
    pr = data.get("pull_request") or {}
    base = pr.get("base") or {}
    head = pr.get("head") or {}
    installation = data.get("installation")

    installation_id: int | None = None
    if isinstance(installation, dict) and isinstance(installation.get("id"), int):
        installation_id = installation["id"]

    return GitHubPullRequestEvent(
        delivery_id=delivery_id,
        action=str(data.get("action", "")),
        repository_id=int(repo["id"]),
        repository_full_name=str(repo["full_name"]),
        installation_id=installation_id,
        pr_number=int(pr.get("number") or data["number"]),
        base_sha=str(base["sha"]),
        head_sha=str(head["sha"]),
        title=pr.get("title"),
        description=pr.get("body"),
        payload_digest=hashlib.sha256(raw_body).hexdigest(),
    )
