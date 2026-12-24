from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import ExecutionMode
from app.domain.models import (
    CacheStatus,
    Category,
    FindingStatus,
    LineSide,
    PublicationStatus,
    ReviewStatus,
    Severity,
)
from app.persistence.models import (
    FindingModel,
    PullRequestModel,
    RepositoryModel,
    ReviewModel,
    WebhookDeliveryModel,
)
from app.reviewer.orchestrator import ReviewExecutionResult


class FindingDetail(BaseModel):
    """Persisted finding read model."""

    file_path: str
    start_line: int
    end_line: int
    line_side: LineSide
    severity: Severity
    category: Category
    title: str
    description: str
    finding_status: FindingStatus
    validation_status: str
    published_status: str


class ReviewDetail(BaseModel):
    """Persisted review read model for API and evaluation reporting."""

    review_id: UUID
    dataset_case_id: str | None = None
    execution_mode: str
    provider: str
    tier: str
    requested_model: str
    actual_model: str | None = None
    route_reason: str
    review_status: ReviewStatus
    publication_status: PublicationStatus
    cache_status: CacheStatus
    input_tokens: int | None = None
    output_tokens: int | None = None
    actual_cost_usd: float | None = None
    estimated_cost_usd: float | None = None
    latency_ms: int | None = None
    failure_reason: str | None = None
    summary: str | None = None
    findings: list[FindingDetail] = Field(default_factory=list)


def create_session_factory(database_url: str) -> sessionmaker[Session]:
    """Create a SQLAlchemy sessionmaker for the configured database URL."""
    engine = create_engine(database_url, pool_pre_ping=True)
    return sessionmaker(bind=engine, expire_on_commit=False)


class ReviewPersistenceService:
    """Durable PostgreSQL/SQLAlchemy persistence service for deliveries and reviews."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def record_webhook_delivery(
        self,
        *,
        delivery_id: str,
        event_type: str,
        payload_digest: str,
        processing_status: str = "RECEIVED",
    ) -> tuple[WebhookDeliveryModel, bool]:
        """Persist delivery idempotently; return (record, is_new)."""
        with self._session_factory() as session:
            row = WebhookDeliveryModel(
                github_delivery_id=delivery_id,
                event_type=event_type,
                payload_digest=payload_digest,
                processing_status=processing_status,
            )
            session.add(row)
            try:
                session.commit()
                session.refresh(row)
                return row, True
            except IntegrityError:
                session.rollback()
                existing = session.scalar(
                    select(WebhookDeliveryModel).where(
                        WebhookDeliveryModel.github_delivery_id == delivery_id
                    )
                )
                if existing is None:
                    raise
                return existing, False

    def get_or_create_repository(
        self,
        *,
        github_repository_id: int,
        full_name: str,
        installation_id: int | None = None,
    ) -> RepositoryModel:
        with self._session_factory() as session:
            existing = session.scalar(
                select(RepositoryModel).where(
                    RepositoryModel.github_repository_id == github_repository_id
                )
            )
            if existing is not None:
                return existing
            row = RepositoryModel(
                github_repository_id=github_repository_id,
                full_name=full_name,
                installation_id=installation_id,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    def get_or_create_pull_request(
        self,
        *,
        repository_id: UUID,
        pr_number: int,
        base_sha: str,
        head_sha: str,
    ) -> PullRequestModel:
        with self._session_factory() as session:
            existing = session.scalar(
                select(PullRequestModel).where(
                    PullRequestModel.repository_id == repository_id,
                    PullRequestModel.pr_number == pr_number,
                    PullRequestModel.head_sha == head_sha,
                )
            )
            if existing is not None:
                return existing
            row = PullRequestModel(
                repository_id=repository_id,
                pr_number=pr_number,
                base_sha=base_sha,
                head_sha=head_sha,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    def create_queued_review(
        self,
        *,
        execution_mode: ExecutionMode,
        provider: str,
        tier: str,
        requested_model: str,
        route_reason: str,
        routing_policy_version: str,
        prompt_version: str,
        schema_version: str,
        pull_request_id: UUID | None = None,
        dataset_case_id: str | None = None,
    ) -> UUID:
        with self._session_factory() as session:
            review = ReviewModel(
                pull_request_id=pull_request_id,
                dataset_case_id=dataset_case_id,
                execution_mode=execution_mode.value,
                provider=provider,
                tier=tier,
                requested_model=requested_model,
                route_reason=route_reason,
                routing_policy_version=routing_policy_version,
                prompt_version=prompt_version,
                schema_version=schema_version,
                review_status=ReviewStatus.QUEUED.value,
                publication_status=PublicationStatus.NOT_APPLICABLE.value,
                cache_status=CacheStatus.BYPASS.value,
            )
            session.add(review)
            session.commit()
            return review.id

    def save_review_outcome(
        self,
        *,
        review_id: UUID,
        result: ReviewExecutionResult,
        publication_status: PublicationStatus,
    ) -> None:
        with self._session_factory() as session:
            review = session.get(ReviewModel, review_id)
            if review is None:
                raise KeyError(f"Review '{review_id}' not found.")

            review.provider = result.provider
            review.tier = result.routing_decision.tier.value
            review.requested_model = result.requested_model
            review.actual_model = result.actual_model
            review.route_reason = result.routing_decision.route_reason
            review.routing_policy_version = result.routing_decision.policy_version
            review.review_status = result.review_status.value
            review.publication_status = publication_status.value
            review.cache_status = result.cache_status.value
            review.input_tokens = result.usage.input_tokens
            review.output_tokens = result.usage.output_tokens
            review.actual_cost_usd = result.cost.actual_cost_usd
            review.estimated_cost_usd = result.cost.estimated_equivalent_cost_usd
            review.pricing_version = result.cost.pricing_version
            review.latency_ms = result.latency_ms
            review.failure_reason = result.failure_reason
            review.summary = result.summary
            review.completed_at = datetime.now(UTC)

            published_flag = (
                "PUBLISHED"
                if publication_status in {PublicationStatus.PUBLISHED, PublicationStatus.RECONCILED}
                else "UNPUBLISHED"
            )

            for f in result.valid_findings:
                session.add(
                    FindingModel(
                        review_id=review.id,
                        file_path=f.file_path,
                        start_line=f.start_line,
                        end_line=f.end_line,
                        line_side=f.line_side.value,
                        severity=f.severity.value,
                        category=f.category.value,
                        title=f.title,
                        description=f.description,
                        suggested_fix=f.suggested_fix,
                        confidence=f.confidence,
                        finding_status=FindingStatus.VALID.value,
                        validation_status="VALID",
                        published_status=published_flag,
                    )
                )

            for unanchored in result.unanchored_findings:
                uf = unanchored.finding
                session.add(
                    FindingModel(
                        review_id=review.id,
                        file_path=uf.file_path,
                        start_line=uf.start_line,
                        end_line=uf.end_line,
                        line_side=uf.line_side.value,
                        severity=uf.severity.value,
                        category=uf.category.value,
                        title=uf.title,
                        description=uf.description,
                        suggested_fix=uf.suggested_fix,
                        confidence=uf.confidence,
                        finding_status=FindingStatus.UNANCHORED.value,
                        validation_status=unanchored.unanchored_reason,
                        published_status=published_flag,
                    )
                )

            for rejected in result.rejected_findings:
                rf = rejected.finding
                session.add(
                    FindingModel(
                        review_id=review.id,
                        file_path=rf.file_path,
                        start_line=rf.start_line,
                        end_line=rf.end_line,
                        line_side=rf.line_side.value,
                        severity=rf.severity.value,
                        category=rf.category.value,
                        title=rf.title,
                        description=rf.description,
                        suggested_fix=rf.suggested_fix,
                        confidence=rf.confidence,
                        finding_status=FindingStatus.REJECTED.value,
                        validation_status=rejected.validation_status,
                        published_status="SKIPPED",
                    )
                )

            session.commit()

    def get_review_details(self, review_id: UUID) -> ReviewDetail | None:
        with self._session_factory() as session:
            review = session.get(ReviewModel, review_id)
            if review is None:
                return None
            return ReviewDetail(
                review_id=review.id,
                dataset_case_id=review.dataset_case_id,
                execution_mode=review.execution_mode,
                provider=review.provider,
                tier=review.tier,
                requested_model=review.requested_model,
                actual_model=review.actual_model,
                route_reason=review.route_reason,
                review_status=ReviewStatus(review.review_status),
                publication_status=PublicationStatus(review.publication_status),
                cache_status=CacheStatus(review.cache_status),
                input_tokens=review.input_tokens,
                output_tokens=review.output_tokens,
                actual_cost_usd=(
                    float(review.actual_cost_usd) if review.actual_cost_usd is not None else None
                ),
                estimated_cost_usd=(
                    float(review.estimated_cost_usd)
                    if review.estimated_cost_usd is not None
                    else None
                ),
                latency_ms=review.latency_ms,
                failure_reason=review.failure_reason,
                summary=review.summary,
                findings=[
                    FindingDetail(
                        file_path=f.file_path,
                        start_line=f.start_line,
                        end_line=f.end_line,
                        line_side=LineSide(f.line_side),
                        severity=Severity(f.severity),
                        category=Category(f.category),
                        title=f.title,
                        description=f.description,
                        finding_status=FindingStatus(f.finding_status),
                        validation_status=f.validation_status,
                        published_status=f.published_status,
                    )
                    for f in review.findings
                ],
            )
