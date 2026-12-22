import hashlib

from app.cache.protocol import RedisClientProtocol


def claim_webhook_delivery(
    redis_client: RedisClientProtocol,
    delivery_id: str,
    *,
    ttl_seconds: int = 86400,
) -> bool:
    """Atomically claim a GitHub delivery ID; return False if already seen."""
    key = f"webhook:delivery:{delivery_id}"
    return bool(redis_client.set(key, "1", ex=ttl_seconds, nx=True))


def _inflight_key(repository: str, pr_number: int, head_sha: str) -> str:
    repo_hash = hashlib.sha256(repository.encode("utf-8")).hexdigest()[:16]
    return f"review:inflight:{repo_hash}:{pr_number}:{head_sha}"


def acquire_inflight_lock(
    redis_client: RedisClientProtocol,
    repository: str,
    pr_number: int,
    head_sha: str,
    *,
    ttl_seconds: int = 300,
) -> bool:
    """Acquire an atomic in-flight review lock for a PR commit."""
    key = _inflight_key(repository, pr_number, head_sha)
    return bool(redis_client.set(key, "1", ex=ttl_seconds, nx=True))


def release_inflight_lock(
    redis_client: RedisClientProtocol,
    repository: str,
    pr_number: int,
    head_sha: str,
) -> None:
    """Release an in-flight review lock."""
    key = _inflight_key(repository, pr_number, head_sha)
    redis_client.delete(key)
