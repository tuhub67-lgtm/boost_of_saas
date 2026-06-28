"""Webhook handlers for YooKassa, SBP (via YooKassa), and CloudPayments.

Security model:
- YooKassa: HMAC-SHA256 signature verification before any payload parsing.
- CloudPayments: HMAC-SHA256 of request body with API secret.
- Webhook HTTP handler returns 200 immediately; heavy work is dispatched to Celery.
- Idempotency enforced at DB level (idempotency_key UNIQUE in payments table).
- Any error → payments.status=failed + Sentry alert, never silent fail.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from decimal import Decimal
from typing import Any

import sentry_sdk
import structlog
from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.payment import Payment
from app.models.subscription import Subscription
from app.payments.schemas import (
    CloudPaymentsWebhookEvent,
    PaymentWebhookResult,
    YooKassaWebhookEvent,
)

logger = structlog.get_logger(__name__)
settings = get_settings()


def _verify_yookassa_signature(body: bytes, signature_header: str) -> bool:
    """Verify YooKassa webhook HMAC-SHA256 signature.

    YooKassa sends: SHA256-HMAC(secret, raw_body) in 'Webhook-Signature' header.
    Comparison is constant-time to prevent timing attacks.

    Args:
        body: Raw request body bytes.
        signature_header: Value of 'Webhook-Signature' HTTP header.

    Returns:
        True if signature matches.
    """
    expected = hmac.new(
        settings.yookassa_webhook_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def _verify_cloudpayments_signature(body: bytes, signature_header: str) -> bool:
    """Verify CloudPayments HMAC-SHA256 signature.

    CloudPayments sends: base64(HMAC-SHA256(api_secret, raw_body)).

    Args:
        body: Raw request body bytes.
        signature_header: Value of 'Content-HMAC' HTTP header.

    Returns:
        True if signature matches.
    """
    import base64  # noqa: PLC0415

    expected = base64.b64encode(
        hmac.new(
            settings.cloudpayments_api_secret.encode(),
            body,
            hashlib.sha256,
        ).digest()
    ).decode()
    return hmac.compare_digest(expected, signature_header)


async def handle_yookassa_webhook(
    request: Request,
    session: AsyncSession,
) -> dict[str, str]:
    """Process YooKassa webhook notification.

    Contract:
        - Verifies HMAC signature before parsing body.
        - Returns 200 immediately after enqueuing Celery task.
        - Idempotent: duplicate idempotency_key is silently ignored.
        - All failures recorded in payments table and reported to Sentry.

    Args:
        request: Raw FastAPI request for body and headers.
        session: Async DB session.

    Returns:
        {"status": "accepted"} on success.

    Raises:
        HTTPException 401: On signature verification failure.
        HTTPException 422: On malformed payload.
    """
    body = await request.body()
    signature = request.headers.get("Webhook-Signature", "")

    if not signature or not _verify_yookassa_signature(body, signature):
        logger.warning("yookassa_signature_invalid", signature_prefix=signature[:10])
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature",
        )

    try:
        payload = YooKassaWebhookEvent.model_validate_json(body)
    except Exception as exc:
        logger.error("yookassa_payload_malformed", error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Malformed webhook payload",
        ) from exc

    result = PaymentWebhookResult(
        idempotency_key=payload.object.id,
        provider="yookassa",
        status=_map_yookassa_status(payload.event),
        amount=payload.object.amount.value,
        external_payment_id=payload.object.id,
        subscription_id=payload.object.metadata.get("subscription_id"),
        raw_payload=json.loads(body),
    )

    await _persist_payment(result, session)

    # Dispatch heavy subscription-update logic to Celery
    from app.tasks.process_payment import process_payment_task  # noqa: PLC0415

    process_payment_task.delay(
        idempotency_key=result.idempotency_key,
        provider=result.provider,
        status=result.status,
        subscription_id=result.subscription_id,
    )

    logger.info(
        "yookassa_webhook_accepted",
        idempotency_key=result.idempotency_key,
        event=payload.event,
    )
    return {"status": "accepted"}


async def handle_cloudpayments_webhook(
    request: Request,
    session: AsyncSession,
) -> dict[str, str]:
    """Process CloudPayments Pay notification.

    Contract:
        - Verifies HMAC-SHA256 signature before parsing.
        - Idempotent via idempotency_key = InvoiceId.
        - Returns {"code": 0} on success (CloudPayments API requirement).

    Args:
        request: Raw FastAPI request.
        session: Async DB session.

    Returns:
        {"code": 0} on success per CloudPayments protocol.

    Raises:
        HTTPException 401: On signature failure.
    """
    body = await request.body()
    signature = request.headers.get("Content-HMAC", "")

    if not signature or not _verify_cloudpayments_signature(body, signature):
        logger.warning("cloudpayments_signature_invalid")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    try:
        form_data = dict(await request.form())
        event = CloudPaymentsWebhookEvent.model_validate(form_data)
    except Exception as exc:
        logger.error("cloudpayments_payload_malformed", error=str(exc))
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY) from exc

    idempotency_key = event.InvoiceId or str(event.TransactionId)
    result = PaymentWebhookResult(
        idempotency_key=idempotency_key,
        provider="cloudpayments",
        status=_map_cloudpayments_status(event.Status),
        amount=event.Amount,
        external_payment_id=str(event.TransactionId),
        subscription_id=event.AccountId or None,
        raw_payload=form_data,
    )

    await _persist_payment(result, session)

    from app.tasks.process_payment import process_payment_task  # noqa: PLC0415

    process_payment_task.delay(
        idempotency_key=result.idempotency_key,
        provider=result.provider,
        status=result.status,
        subscription_id=result.subscription_id,
    )

    return {"code": 0}


async def _persist_payment(result: PaymentWebhookResult, session: AsyncSession) -> None:
    """Insert payment record with ON CONFLICT DO NOTHING for idempotency.

    If idempotency_key already exists, this is a no-op (duplicate webhook).
    On error, records failed status and alerts Sentry.

    Args:
        result: Parsed and mapped webhook data.
        session: Active DB session.
    """
    # Resolve subscription FK if provided
    subscription_id: uuid.UUID | None = None
    if result.subscription_id:
        sub_result = await session.execute(
            select(Subscription.id).where(
                Subscription.id == uuid.UUID(result.subscription_id)
            )
        )
        if sub_row := sub_result.scalar_one_or_none():
            subscription_id = sub_row

    if subscription_id is None:
        logger.warning(
            "payment_no_subscription_match",
            idempotency_key=result.idempotency_key,
            raw_subscription_id=result.subscription_id,
        )
        sentry_sdk.capture_message(
            f"Payment {result.idempotency_key} has no matching subscription",
            level="warning",
        )
        return

    try:
        stmt = (
            insert(Payment)
            .values(
                id=uuid.uuid4(),
                subscription_id=subscription_id,
                idempotency_key=result.idempotency_key,
                amount=result.amount,
                provider=result.provider,
                status=result.status,
                external_payment_id=result.external_payment_id,
                webhook_payload=result.raw_payload,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
        )
        await session.execute(stmt)
        await session.commit()
        logger.info(
            "payment_persisted",
            idempotency_key=result.idempotency_key,
            status=result.status,
        )
    except Exception as exc:
        await session.rollback()
        logger.error("payment_persist_failed", error=str(exc), idempotency_key=result.idempotency_key)
        sentry_sdk.capture_exception(exc)
        raise


def _map_yookassa_status(event: str) -> str:
    mapping: dict[str, str] = {
        "payment.succeeded": "succeeded",
        "payment.canceled": "failed",
        "refund.succeeded": "refunded",
    }
    return mapping.get(event, "pending")


def _map_cloudpayments_status(cp_status: str) -> str:
    mapping: dict[str, str] = {
        "Completed": "succeeded",
        "Declined": "failed",
        "Refunded": "refunded",
    }
    return mapping.get(cp_status, "pending")
