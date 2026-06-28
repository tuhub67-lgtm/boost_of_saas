"""Payment webhook endpoints.

POST /v1/webhooks/yookassa      — YooKassa payment notifications.
POST /v1/webhooks/cloudpayments — CloudPayments Pay notifications.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.payments.webhooks import handle_cloudpayments_webhook, handle_yookassa_webhook

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/yookassa", include_in_schema=False)
async def yookassa_webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """YooKassa webhook receiver.

    Verifies HMAC signature, persists payment record, enqueues subscription update.

    Contract:
        - Returns 200 immediately regardless of processing outcome.
        - Signature failure → 401 (no 200 retry-loop from YooKassa).
        - All internal errors captured in Sentry.
    """
    return await handle_yookassa_webhook(request=request, session=session)


@router.post("/cloudpayments", include_in_schema=False)
async def cloudpayments_webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """CloudPayments Pay notification receiver.

    Returns {"code": 0} on success per CloudPayments protocol.

    Contract:
        - Verifies HMAC-SHA256 signature before parsing.
        - {"code": 0} = accepted, non-zero = retry (use cautiously).
    """
    return await handle_cloudpayments_webhook(request=request, session=session)
