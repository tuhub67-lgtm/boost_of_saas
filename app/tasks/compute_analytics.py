"""Celery task: hourly analytics rollups for LTV, churn, and cost metrics."""

from __future__ import annotations

import sentry_sdk
import structlog

from app.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(
    bind=True,
    name="app.tasks.compute_analytics.compute_all_analytics",
    max_retries=1,
    acks_late=True,
)  # type: ignore[misc]
def compute_all_analytics(self: object) -> dict[str, str]:
    """Compute hourly cohort analytics: avg cost per request, churn count, revenue.

    Inserts aggregated records into analytics_events for BI consumption.
    Designed to run hourly via Celery Beat.

    Returns:
        Dict with computed metric summaries.
    """
    import asyncio  # noqa: PLC0415
    import uuid  # noqa: PLC0415
    from datetime import datetime, timezone, timedelta  # noqa: PLC0415

    from sqlalchemy import func, select, text  # noqa: PLC0415

    from app.database import AsyncSessionLocal  # noqa: PLC0415
    from app.models.ai_request import AIRequest  # noqa: PLC0415
    from app.models.analytics import AnalyticsEvent  # noqa: PLC0415
    from app.models.subscription import Subscription  # noqa: PLC0415

    async def _run() -> dict[str, str]:
        async with AsyncSessionLocal() as session:
            now = datetime.now(timezone.utc)
            one_hour_ago = now - timedelta(hours=1)

            # Average cost per AI request in last hour (unit economics target: ≤0.02 ₽)
            cost_result = await session.execute(
                select(
                    func.avg(AIRequest.cost_rub).label("avg_cost"),
                    func.count().label("total_requests"),
                    func.sum(
                        text("CASE WHEN cache_hit THEN 1 ELSE 0 END")
                    ).label("cache_hits"),
                ).where(
                    AIRequest.created_at >= one_hour_ago,
                    AIRequest.status == "completed",
                )
            )
            cost_row = cost_result.fetchone()
            avg_cost = float(cost_row.avg_cost or 0)
            total_requests = int(cost_row.total_requests or 0)
            cache_hits = int(cost_row.cache_hits or 0)

            # Monthly churn: subscriptions cancelled in last 30 days
            thirty_days_ago = now - timedelta(days=30)
            churn_result = await session.execute(
                select(func.count()).where(
                    Subscription.cancelled_at >= thirty_days_ago,
                )
            )
            churn_count = churn_result.scalar_one() or 0

            # Log aggregate event for BI
            event = AnalyticsEvent(
                id=uuid.uuid4(),
                business_id=uuid.UUID("00000000-0000-0000-0000-000000000000"),  # system aggregate
                event_type="hourly_metrics_rollup",
                payload={
                    "avg_cost_rub": avg_cost,
                    "total_requests": total_requests,
                    "cache_hits": cache_hits,
                    "cache_hit_rate": cache_hits / total_requests if total_requests else 0,
                    "churn_count_30d": churn_count,
                    "computed_at": now.isoformat(),
                },
                occurred_at=now,
            )
            session.add(event)
            await session.commit()

            logger.info(
                "analytics_rollup_complete",
                avg_cost_rub=avg_cost,
                total_requests=total_requests,
                cache_hit_rate=cache_hits / total_requests if total_requests else 0,
                churn_count=churn_count,
            )
            return {
                "avg_cost_rub": str(round(avg_cost, 4)),
                "total_requests": str(total_requests),
                "churn_count_30d": str(churn_count),
            }

    try:
        return asyncio.get_event_loop().run_until_complete(_run())
    except Exception as exc:
        sentry_sdk.capture_exception(exc)
        logger.error("analytics_rollup_failed", error=str(exc))
        raise
