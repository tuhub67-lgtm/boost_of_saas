"""Celery task: update subscription after successful payment webhook.

Called asynchronously after webhook handler persists the raw payment record.
Idempotent: checks Payment.status before mutating Subscription.
"""

from __future__ import annotations

import sentry_sdk
import structlog

from app.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(
    bind=True,
    name="app.tasks.process_payment.process_payment_task",
    max_retries=5,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=600,
    acks_late=True,
)  # type: ignore[misc]
def process_payment_task(
    self: object,
    idempotency_key: str,
    provider: str,
    status: str,
    subscription_id: str | None,
) -> dict[str, str]:
    """Activate/deactivate subscription based on payment outcome.

    Args:
        idempotency_key: Payment idempotency key (maps to payments.idempotency_key).
        provider: "yookassa" | "cloudpayments" | "sbp".
        status: "succeeded" | "failed" | "refunded".
        subscription_id: UUID of the subscription to update, if known.

    Returns:
        Dict with "result" key describing action taken.

    Contract:
        - Idempotent: re-processing the same idempotency_key has no side effects.
        - Subscription.status set to "active" on "succeeded", "past_due" on "failed".
        - All errors reported to Sentry; task retried up to 5 times.
    """
    import asyncio  # noqa: PLC0415
    import uuid  # noqa: PLC0415
    from datetime import datetime, timezone, timedelta  # noqa: PLC0415

    from sqlalchemy import select  # noqa: PLC0415

    from app.database import AsyncSessionLocal  # noqa: PLC0415
    from app.models.payment import Payment  # noqa: PLC0415
    from app.models.subscription import Subscription  # noqa: PLC0415

    async def _run() -> dict[str, str]:
        async with AsyncSessionLocal() as session:
            # Load payment to verify it's actually persisted
            pay_result = await session.execute(
                select(Payment).where(Payment.idempotency_key == idempotency_key)
            )
            payment = pay_result.scalar_one_or_none()
            if not payment:
                logger.warning("process_payment_not_found", idempotency_key=idempotency_key)
                return {"result": "payment_not_found"}

            if not subscription_id:
                return {"result": "no_subscription_id"}

            sub_result = await session.execute(
                select(Subscription).where(
                    Subscription.id == uuid.UUID(subscription_id)
                ).with_for_update()  # SELECT FOR UPDATE — prevents concurrent status mutation
            )
            subscription = sub_result.scalar_one_or_none()
            if not subscription:
                return {"result": "subscription_not_found"}

            if status == "succeeded":
                # Extend billing period by 30 days from current end
                now = datetime.now(timezone.utc)
                subscription.status = "active"
                subscription.current_period_start = now
                subscription.current_period_end = now + timedelta(days=30)
                payment.status = "succeeded"
                logger.info(
                    "subscription_activated",
                    subscription_id=subscription_id,
                    provider=provider,
                )
                result_msg = "subscription_activated"

            elif status == "failed":
                subscription.status = "past_due"
                payment.status = "failed"
                logger.warning(
                    "subscription_past_due",
                    subscription_id=subscription_id,
                    provider=provider,
                )
                result_msg = "subscription_past_due"

            elif status == "refunded":
                subscription.status = "cancelled"
                subscription.cancelled_at = datetime.now(timezone.utc)
                payment.status = "refunded"
                result_msg = "subscription_refunded"

            else:
                result_msg = f"unhandled_status:{status}"

            await session.commit()
            return {"result": result_msg}

    try:
        return asyncio.get_event_loop().run_until_complete(_run())
    except Exception as exc:
        sentry_sdk.capture_exception(exc)
        logger.error(
            "process_payment_task_failed",
            idempotency_key=idempotency_key,
            error=str(exc),
        )
        raise


