import hashlib
import json

from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError

from app.cache.protocol import RedisClientProtocol
from app.domain.models import CacheStatus, ReviewFinding, ReviewStatus
from app.reviewer.validator import UnanchoredFinding

_CACHEABLE_STATUSES = frozenset({ReviewStatus.COMPLETED, ReviewStatus.NO_ISSUES})


class ReviewCacheKeyInputs(BaseModel):
    """All review-affecting inputs that must be represented in the Redis cache key."""

    repository_id: str = Field(min_length=1)
    patch_hash: str = Field(min_length=1)
    context_hash: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    model_config_hash: str = Field(min_length=1)
    schema_version: str = Field(min_length=1)
    routing_config_hash: str = Field(min_length=1)
    cache_schema_version: str = Field(default="cache-v1", min_length=1)


class CachedReviewEntry(BaseModel):
    """Validated review result stored in Redis."""

    summary: str
    review_status: ReviewStatus
    valid_findings: list[ReviewFinding] = Field(default_factory=list)
    unanchored_findings: list[UnanchoredFinding] = Field(default_factory=list)
    model_id: str
    actual_model: str
    provider: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_schema_version: str = "cache-v1"


def build_review_cache_key(inputs: ReviewCacheKeyInputs) -> str:
    """Build a deterministic SHA-256 Redis key over all review-affecting inputs."""
    canonical = json.dumps(inputs.model_dump(), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"review:cache:{digest}"


class ReviewCache:
    """Redis-backed cache for completed, validated PR reviews with safe degraded mode."""

    def __init__(self, redis_client: RedisClientProtocol, *, ttl_seconds: int = 86400) -> None:
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds

    def get(self, inputs: ReviewCacheKeyInputs) -> tuple[CacheStatus, CachedReviewEntry | None]:
        """Look up a cached review; return ERROR on Redis outage, never a false hit."""
        key = build_review_cache_key(inputs)
        try:
            raw = self._redis.get(key)
        except RedisError:
            return CacheStatus.ERROR, None

        if raw is None:
            return CacheStatus.MISS, None

        try:
            entry = CachedReviewEntry.model_validate_json(raw)
        except ValidationError:
            return CacheStatus.MISS, None

        if entry.cache_schema_version != inputs.cache_schema_version:
            return CacheStatus.MISS, None
        if entry.review_status not in _CACHEABLE_STATUSES:
            return CacheStatus.MISS, None

        return CacheStatus.HIT, entry

    def set(self, inputs: ReviewCacheKeyInputs, entry: CachedReviewEntry) -> bool:
        """Store only COMPLETED or NO_ISSUES reviews in Redis."""
        if entry.review_status not in _CACHEABLE_STATUSES:
            return False

        key = build_review_cache_key(inputs)
        try:
            self._redis.set(key, entry.model_dump_json(), ex=self._ttl_seconds)
            return True
        except RedisError:
            return False
