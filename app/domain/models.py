from enum import StrEnum

from pydantic import BaseModel, Field, model_validator


class Severity(StrEnum):
    """Canonical severity levels for review findings."""

    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


class Category(StrEnum):
    """Canonical defect categories for review findings."""

    LOGIC = "LOGIC"
    RUNTIME = "RUNTIME"
    SECURITY = "SECURITY"
    PERFORMANCE = "PERFORMANCE"
    RELIABILITY = "RELIABILITY"


class ReviewStatus(StrEnum):
    """Lifecycle and completion statuses for a PR review."""

    RECEIVED = "RECEIVED"
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    NO_ISSUES = "NO_ISSUES"
    FAILED = "FAILED"


class PublicationStatus(StrEnum):
    """GitHub comment publication status tracked separately from review completion."""

    NOT_APPLICABLE = "NOT_APPLICABLE"
    PENDING = "PENDING"
    PUBLISHED = "PUBLISHED"
    RECONCILED = "RECONCILED"
    FAILED = "FAILED"


class CacheStatus(StrEnum):
    """Redis review cache outcome."""

    HIT = "HIT"
    MISS = "MISS"
    BYPASS = "BYPASS"
    ERROR = "ERROR"


class ModelTier(StrEnum):
    """Logical model tiers used by the deterministic router."""

    SMALL = "small"
    LARGE = "large"


class RiskLevel(StrEnum):
    """Deterministic risk classification level for a PR."""

    LOW = "low"
    HIGH = "high"


class FileChangeType(StrEnum):
    """Normalized file change type in a pull request."""

    ADDED = "ADDED"
    MODIFIED = "MODIFIED"
    DELETED = "DELETED"
    RENAMED = "RENAMED"


class FindingStatus(StrEnum):
    """Validation and anchoring outcome for a review finding."""

    VALID = "VALID"
    UNANCHORED = "UNANCHORED"
    REJECTED = "REJECTED"


class LineSide(StrEnum):
    """Diff side for a finding's line numbers (mirrors GitHub LEFT/RIGHT)."""

    RIGHT = "RIGHT"
    LEFT = "LEFT"


class ReviewFinding(BaseModel):
    """A single structured code review finding produced by an LLM."""

    file_path: str = Field(min_length=1, max_length=512)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    line_side: LineSide = LineSide.RIGHT
    severity: Severity
    category: Category
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=4000)
    suggested_fix: str | None = Field(default=None, max_length=4000)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_line_range(self) -> "ReviewFinding":
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line.")
        return self


class ReviewEnvelope(BaseModel):
    """Top-level structured review response returned by the LLM."""

    summary: str = Field(min_length=1, max_length=4000)
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=50)
    review_status: ReviewStatus

    @model_validator(mode="after")
    def _validate_status_consistency(self) -> "ReviewEnvelope":
        if self.review_status == ReviewStatus.NO_ISSUES and self.findings:
            raise ValueError("review_status cannot be NO_ISSUES when findings is non-empty.")
        return self


class ChangedFile(BaseModel):
    """Normalized representation of a single changed file in a PR."""

    path: str = Field(min_length=1)
    previous_path: str | None = None
    change_type: FileChangeType
    additions: int = Field(ge=0)
    deletions: int = Field(ge=0)
    patch: str | None = None
    changed_lines: set[int] = Field(default_factory=set)
    hunk_lines: set[int] = Field(default_factory=set)
    deleted_lines: set[int] = Field(default_factory=set)
    content_hash: str | None = None
    is_binary: bool = False
    is_filtered: bool = False
    skip_reason: str | None = None


class PullRequestDiff(BaseModel):
    """Provider-independent normalized diff for a pull request or replay case."""

    repository: str = Field(min_length=1)
    pr_number: int | None = None
    base_sha: str | None = None
    head_sha: str | None = None
    title: str | None = None
    description: str | None = None
    files: list[ChangedFile] = Field(default_factory=list)
    additions: int = Field(ge=0)
    deletions: int = Field(ge=0)
    files_changed: int = Field(ge=0)


class RiskAssessment(BaseModel):
    """Output of deterministic PR risk classification."""

    risk_level: RiskLevel
    signals: list[str] = Field(default_factory=list)
    explanation: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)


class RoutingDecision(BaseModel):
    """Explainable model routing decision for a pull request."""

    tier: ModelTier
    model_id: str = Field(min_length=1)
    route_reason: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    risk_assessment: RiskAssessment


class TokenUsage(BaseModel):
    """Normalized token usage reported by an LLM provider."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cache_read_tokens: int | None = Field(default=None, ge=0)
    cache_write_tokens: int | None = Field(default=None, ge=0)


class LLMResponse(BaseModel):
    """Provider-independent normalized LLM completion response."""

    content: str
    provider: str = Field(min_length=1)
    requested_model: str = Field(min_length=1)
    actual_model: str = Field(min_length=1)
    usage: TokenUsage
    provider_cost_usd: float | None = Field(default=None, ge=0.0)
    request_id: str | None = None
    finish_reason: str | None = None
    latency_ms: int = Field(ge=0)
