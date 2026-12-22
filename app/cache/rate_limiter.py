from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel

from app.cache.protocol import RedisClientProtocol
from app.core.config import ModelLimits


class RateLimitDecision(BaseModel):
    """Result of checking per-minute and daily provider quotas."""

    allowed: bool
    reason: str | None = None
    quota_exhausted: bool = False
    retry_after_seconds: int | None = None


class RateLimitCoordinator:
    """Redis-backed RPM/RPD/TPM/TPD coordinator for Groq free-tier limits."""

    def __init__(
        self,
        redis_client: RedisClientProtocol,
        *,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._redis = redis_client
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

    def _current_int(self, key: str) -> int:
        raw = self._redis.get(key)
        return int(raw) if raw is not None else 0

    def check_and_consume(
        self,
        model_id: str,
        limits: ModelLimits,
        *,
        estimated_tokens: int = 0,
    ) -> RateLimitDecision:
        """Check daily and per-minute budgets; consume request/token slots if allowed."""
        now = self._now_fn()
        day_bucket = now.strftime("%Y-%m-%d")
        min_bucket = now.strftime("%Y-%m-%dT%H:%M")

        rpd_key = f"rl:rpd:{model_id}:{day_bucket}"
        tpd_key = f"rl:tpd:{model_id}:{day_bucket}"
        rpm_key = f"rl:rpm:{model_id}:{min_bucket}"
        tpm_key = f"rl:tpm:{model_id}:{min_bucket}"

        if self._current_int(rpd_key) + 1 > limits.requests_per_day:
            return RateLimitDecision(
                allowed=False,
                reason="daily_requests_exhausted",
                quota_exhausted=True,
            )

        if self._current_int(tpd_key) + estimated_tokens > limits.tokens_per_day:
            return RateLimitDecision(
                allowed=False,
                reason="daily_tokens_exhausted",
                quota_exhausted=True,
            )

        seconds_to_next_min = max(1, 60 - now.second)
        if self._current_int(rpm_key) + 1 > limits.requests_per_minute:
            return RateLimitDecision(
                allowed=False,
                reason="rpm_limit_reached",
                quota_exhausted=False,
                retry_after_seconds=seconds_to_next_min,
            )

        if self._current_int(tpm_key) + estimated_tokens > limits.tokens_per_minute:
            return RateLimitDecision(
                allowed=False,
                reason="tpm_limit_reached",
                quota_exhausted=False,
                retry_after_seconds=seconds_to_next_min,
            )

        self._redis.incrby(rpd_key, 1)
        self._redis.expire(rpd_key, 90000)
        self._redis.incrby(rpm_key, 1)
        self._redis.expire(rpm_key, 120)

        if estimated_tokens > 0:
            self._redis.incrby(tpd_key, estimated_tokens)
            self._redis.expire(tpd_key, 90000)
            self._redis.incrby(tpm_key, estimated_tokens)
            self._redis.expire(tpm_key, 120)

        return RateLimitDecision(allowed=True)
