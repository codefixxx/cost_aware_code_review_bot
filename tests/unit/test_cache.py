from datetime import UTC, datetime

import pytest
from redis.exceptions import RedisError

from app.cache.dedup import (
    acquire_inflight_lock,
    claim_webhook_delivery,
    release_inflight_lock,
)
from app.cache.rate_limiter import RateLimitCoordinator
from app.cache.review_cache import (
    CachedReviewEntry,
    ReviewCache,
    ReviewCacheKeyInputs,
    build_review_cache_key,
)
from app.core.config import ModelLimits
from app.domain.models import (
    CacheStatus,
    Category,
    LineSide,
    ReviewFinding,
    ReviewStatus,
    Severity,
)
from app.reviewer.validator import UnanchoredFinding


class FakeRedis:
    """In-memory Redis test double supporting TTL, NX, incr, and outage simulation."""

    def __init__(self, *, fail_all: bool = False) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}
        self._now: float = 1_000_000.0
        self.fail_all = fail_all

    def advance_time(self, seconds: float) -> None:
        self._now += seconds

    def _purge_if_expired(self, key: str) -> None:
        item = self._store.get(key)
        if item is not None and item[1] is not None and self._now >= item[1]:
            del self._store[key]

    def get(self, key: str) -> str | None:
        if self.fail_all:
            raise RedisError("Redis unavailable")
        self._purge_if_expired(key)
        item = self._store.get(key)
        return item[0] if item is not None else None

    def set(
        self,
        key: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        if self.fail_all:
            raise RedisError("Redis unavailable")
        self._purge_if_expired(key)
        if nx and key in self._store:
            return False
        expires_at = (self._now + ex) if ex is not None else None
        self._store[key] = (value, expires_at)
        return True

    def delete(self, *keys: str) -> int:
        if self.fail_all:
            raise RedisError("Redis unavailable")
        deleted = 0
        for key in keys:
            if key in self._store:
                del self._store[key]
                deleted += 1
        return deleted

    def incrby(self, key: str, amount: int = 1) -> int:
        if self.fail_all:
            raise RedisError("Redis unavailable")
        self._purge_if_expired(key)
        current = int(self._store[key][0]) if key in self._store else 0
        new_val = current + amount
        exp = self._store[key][1] if key in self._store else None
        self._store[key] = (str(new_val), exp)
        return new_val

    def expire(self, key: str, seconds: int) -> bool:
        if self.fail_all:
            raise RedisError("Redis unavailable")
        if key not in self._store:
            return False
        val, _ = self._store[key]
        self._store[key] = (val, self._now + seconds)
        return True


def _base_key_inputs(**overrides: str) -> ReviewCacheKeyInputs:
    data: dict[str, str] = {
        "repository_id": "codefixxx/cost_aware_code_review_bot",
        "patch_hash": "patch_abc123",
        "context_hash": "ctx_base1_head2",
        "prompt_version": "prompt-v1",
        "model_id": "openai/gpt-oss-20b",
        "model_config_hash": "mcfg-v1",
        "schema_version": "schema-v1",
        "routing_config_hash": "routing-v1",
        "cache_schema_version": "cache-v1",
    }
    data.update(overrides)
    return ReviewCacheKeyInputs(**data)


def _sample_entry(status: ReviewStatus = ReviewStatus.NO_ISSUES) -> CachedReviewEntry:
    return CachedReviewEntry(
        summary="Clean PR.",
        review_status=status,
        valid_findings=[],
        model_id="openai/gpt-oss-20b",
        actual_model="openai/gpt-oss-20b",
        provider="mock",
        input_tokens=100,
        output_tokens=20,
    )


def test_cache_hit_on_identical_inputs() -> None:
    redis = FakeRedis()
    cache = ReviewCache(redis, ttl_seconds=3600)
    inputs = _base_key_inputs()

    assert cache.set(inputs, _sample_entry(ReviewStatus.COMPLETED)) is True
    status, entry = cache.get(inputs)
    assert status == CacheStatus.HIT
    assert entry is not None
    assert entry.summary == "Clean PR."


def test_cache_roundtrip_preserves_line_side_and_unanchored_findings() -> None:
    redis = FakeRedis()
    cache = ReviewCache(redis, ttl_seconds=3600)
    inputs = _base_key_inputs()
    valid_finding = ReviewFinding(
        file_path="src/a.py",
        start_line=10,
        end_line=10,
        line_side=LineSide.RIGHT,
        severity=Severity.MEDIUM,
        category=Category.LOGIC,
        title="Valid finding",
        description="On right side.",
    )
    unanchored = UnanchoredFinding(
        finding=ReviewFinding(
            file_path="src/a.py",
            start_line=10,
            end_line=10,
            line_side=LineSide.LEFT,
            severity=Severity.HIGH,
            category=Category.SECURITY,
            title="Deleted check",
            description="On left side.",
        ),
        unanchored_reason="DELETED_CODE",
        reason="References deleted code.",
    )
    entry = CachedReviewEntry(
        summary="Mixed findings.",
        review_status=ReviewStatus.COMPLETED,
        valid_findings=[valid_finding],
        unanchored_findings=[unanchored],
        model_id="openai/gpt-oss-20b",
        actual_model="openai/gpt-oss-20b",
        provider="mock",
        input_tokens=100,
        output_tokens=20,
    )
    assert cache.set(inputs, entry) is True
    status, loaded = cache.get(inputs)
    assert status == CacheStatus.HIT
    assert loaded is not None
    assert loaded.valid_findings[0].line_side == LineSide.RIGHT
    assert len(loaded.unanchored_findings) == 1
    assert loaded.unanchored_findings[0].finding.line_side == LineSide.LEFT
    assert loaded.unanchored_findings[0].unanchored_reason == "DELETED_CODE"


@pytest.mark.parametrize(
    "field_name",
    [
        "patch_hash",
        "prompt_version",
        "model_id",
        "model_config_hash",
        "context_hash",
        "routing_config_hash",
        "schema_version",
        "cache_schema_version",
    ],
)
def test_cache_miss_when_any_review_affecting_input_changes(field_name: str) -> None:
    redis = FakeRedis()
    cache = ReviewCache(redis, ttl_seconds=3600)
    base_inputs = _base_key_inputs()
    cache.set(base_inputs, _sample_entry())

    changed_inputs = _base_key_inputs(**{field_name: "changed_value"})
    assert build_review_cache_key(base_inputs) != build_review_cache_key(changed_inputs)

    status, entry = cache.get(changed_inputs)
    assert status == CacheStatus.MISS
    assert entry is None


@pytest.mark.parametrize("uncacheable", [ReviewStatus.FAILED, ReviewStatus.PARTIAL])
def test_failed_and_partial_reviews_are_never_cached(uncacheable: ReviewStatus) -> None:
    redis = FakeRedis()
    cache = ReviewCache(redis, ttl_seconds=3600)
    inputs = _base_key_inputs()

    stored = cache.set(inputs, _sample_entry(uncacheable))
    assert stored is False
    status, entry = cache.get(inputs)
    assert status == CacheStatus.MISS
    assert entry is None


def test_expired_cache_entry_returns_miss() -> None:
    redis = FakeRedis()
    cache = ReviewCache(redis, ttl_seconds=60)
    inputs = _base_key_inputs()
    cache.set(inputs, _sample_entry())

    redis.advance_time(61)
    status, entry = cache.get(inputs)
    assert status == CacheStatus.MISS
    assert entry is None


def test_redis_unavailable_degrades_safely_without_false_hit() -> None:
    redis = FakeRedis(fail_all=True)
    cache = ReviewCache(redis, ttl_seconds=3600)
    inputs = _base_key_inputs()

    assert cache.set(inputs, _sample_entry()) is False
    status, entry = cache.get(inputs)
    assert status == CacheStatus.ERROR
    assert entry is None


def test_webhook_idempotency_and_concurrent_inflight_locks() -> None:
    redis = FakeRedis()
    assert claim_webhook_delivery(redis, "deliv-1") is True
    assert claim_webhook_delivery(redis, "deliv-1") is False

    assert acquire_inflight_lock(redis, "org/repo", 10, "sha1") is True
    assert acquire_inflight_lock(redis, "org/repo", 10, "sha1") is False
    release_inflight_lock(redis, "org/repo", 10, "sha1")
    assert acquire_inflight_lock(redis, "org/repo", 10, "sha1") is True


def test_rate_limit_coordinator_enforces_rpm_and_daily_quota() -> None:
    redis = FakeRedis()
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
    coordinator = RateLimitCoordinator(redis, now_fn=lambda: now)
    limits = ModelLimits(
        requests_per_minute=2,
        requests_per_day=3,
        tokens_per_minute=1000,
        tokens_per_day=2000,
        context_window=131072,
    )

    d1 = coordinator.check_and_consume("openai/gpt-oss-20b", limits, estimated_tokens=200)
    d2 = coordinator.check_and_consume("openai/gpt-oss-20b", limits, estimated_tokens=200)
    d3 = coordinator.check_and_consume("openai/gpt-oss-20b", limits, estimated_tokens=200)
    assert d1.allowed is True
    assert d2.allowed is True
    assert d3.allowed is False
    assert d3.quota_exhausted is False  # temporary RPM limit

    # Advance 1 minute -> RPM resets, 3rd daily request succeeds, 4th hits RPD quota
    now_next_min = datetime(2026, 12, 22, 12, 1, 0, tzinfo=UTC)
    coordinator_next = RateLimitCoordinator(redis, now_fn=lambda: now_next_min)
    d4 = coordinator_next.check_and_consume("openai/gpt-oss-20b", limits, estimated_tokens=200)
    d5 = coordinator_next.check_and_consume("openai/gpt-oss-20b", limits, estimated_tokens=200)
    assert d4.allowed is True
    assert d5.allowed is False
    assert d5.quota_exhausted is True
