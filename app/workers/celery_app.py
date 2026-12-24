from celery import Celery

from app.core.config import ExecutionMode, Settings


def create_celery_app(settings: Settings | None = None) -> Celery:
    """Create and configure the Celery application."""
    active = settings or Settings()
    celery = Celery(
        "cost_aware_code_review_bot",
        broker=active.redis_url,
        backend=active.redis_url,
    )
    celery.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        task_always_eager=(active.execution_mode == ExecutionMode.TEST),
    )
    return celery


celery_app = create_celery_app()
