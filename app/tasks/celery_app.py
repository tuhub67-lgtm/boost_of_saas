"""Celery application factory with Redis/RabbitMQ broker support."""

from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "boost_of_saas",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "app.tasks.generate_content",
        "app.tasks.publish_post",
        "app.tasks.daily_digest",
        "app.tasks.compute_analytics",
        "app.tasks.process_payment",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # Retry policy defaults (overridden per-task where needed)
    task_acks_late=True,           # re-queue on worker crash
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # fair dispatch, no prefetch starvation
    # Dead letter: tasks exhausting retries go to DLQ exchange
    task_routes={
        "app.tasks.generate_content.*": {"queue": "generation"},
        "app.tasks.publish_post.*": {"queue": "publishing"},
        "app.tasks.daily_digest.*": {"queue": "digest"},
        "app.tasks.compute_analytics.*": {"queue": "analytics"},
        "app.tasks.process_payment.*": {"queue": "payments"},
    },
    # Beat schedule for periodic tasks
    beat_schedule={
        "daily-digest": {
            "task": "app.tasks.daily_digest.send_daily_digest",
            "schedule": 86400,  # every 24h; align to 08:00 local via crontab in prod
        },
        "compute-analytics": {
            "task": "app.tasks.compute_analytics.compute_all_analytics",
            "schedule": 3600,   # hourly rollups
        },
    },
)
