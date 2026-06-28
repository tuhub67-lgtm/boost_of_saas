"""Celery task: «Пульс региона» daily digest generation for all active businesses."""

from __future__ import annotations

import sentry_sdk
import structlog

from app.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(
    bind=True,
    name="app.tasks.daily_digest.send_daily_digest",
    max_retries=2,
    autoretry_for=(Exception,),
    retry_backoff=True,
    acks_late=True,
)  # type: ignore[misc]
def send_daily_digest(self: object) -> dict[str, int]:
    """Generate and queue «Пульс региона» digest posts for all active Podyom subscribers.

    Dispatches one generate_content_task per eligible business.
    Designed to run once daily via Celery Beat.

    Returns:
        Dict with "dispatched" count of sub-tasks queued.
    """
    import asyncio  # noqa: PLC0415

    from sqlalchemy import select  # noqa: PLC0415
    import uuid  # noqa: PLC0415

    from app.database import AsyncSessionLocal  # noqa: PLC0415
    from app.models.subscription import Subscription  # noqa: PLC0415
    from app.tasks.generate_content import generate_content_task  # noqa: PLC0415

    async def _collect_businesses() -> list[str]:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Subscription.business_id).where(
                    Subscription.plan == "podyom",
                    Subscription.status.in_(["active", "trial"]),
                )
            )
            return [str(row[0]) for row in result.all()]

    try:
        business_ids = asyncio.get_event_loop().run_until_complete(_collect_businesses())
    except Exception as exc:
        sentry_sdk.capture_exception(exc)
        raise

    dispatched = 0
    for biz_id in business_ids:
        generate_content_task.delay(
            business_id=biz_id,
            request_id=f"digest-{biz_id}-{__import__('time').strftime('%Y%m%d')}",
            prompt=(
                "Создай ежедневный дайджест «Пульс региона»: топ-3 местных события, "
                "релевантных для малого бизнеса в нише клиента. Формат: короткий пост для Telegram."
            ),
            system_prompt="Ты — редактор регионального делового издания. Пиши кратко и по делу.",
            content_type="digest",
            max_tokens=800,
        )
        dispatched += 1

    logger.info("daily_digest_dispatched", count=dispatched)
    return {"dispatched": dispatched}
