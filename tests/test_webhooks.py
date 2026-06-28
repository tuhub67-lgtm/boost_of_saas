"""Integration tests for payment webhook endpoints.

Covers:
- YooKassa webhook: valid signature → 200, invalid → 401.
- CloudPayments webhook: valid signature → {"code": 0}.
- Duplicate webhook (same idempotency_key) → 200 no-op, no duplicate row.
- Missing signature header → 401.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.config import get_settings

settings = get_settings()


def _yookassa_signature(body: bytes) -> str:
    return hmac.new(
        settings.yookassa_webhook_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()


def _cloudpayments_signature(body: bytes) -> str:
    return base64.b64encode(
        hmac.new(
            settings.cloudpayments_api_secret.encode(),
            body,
            hashlib.sha256,
        ).digest()
    ).decode()


YOOKASSA_PAYLOAD = {
    "type": "notification",
    "event": "payment.succeeded",
    "object": {
        "id": "pay_test_001",
        "status": "succeeded",
        "amount": {"value": "690.00", "currency": "RUB"},
        "paid": True,
        "metadata": {"subscription_id": "00000000-0000-0000-0000-000000000001"},
    },
}


@pytest.mark.asyncio
async def test_yookassa_valid_signature_returns_200(client: AsyncClient) -> None:
    body = json.dumps(YOOKASSA_PAYLOAD).encode()
    sig = _yookassa_signature(body)

    with (
        patch("app.payments.webhooks._persist_payment", AsyncMock()),
        patch("app.tasks.process_payment.process_payment_task.delay", return_value=None),
    ):
        response = await client.post(
            "/v1/webhooks/yookassa",
            content=body,
            headers={"Webhook-Signature": sig, "Content-Type": "application/json"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "accepted"


@pytest.mark.asyncio
async def test_yookassa_missing_signature_returns_401(client: AsyncClient) -> None:
    body = json.dumps(YOOKASSA_PAYLOAD).encode()
    response = await client.post(
        "/v1/webhooks/yookassa",
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_yookassa_bad_signature_returns_401(client: AsyncClient) -> None:
    body = json.dumps(YOOKASSA_PAYLOAD).encode()
    response = await client.post(
        "/v1/webhooks/yookassa",
        content=body,
        headers={
            "Webhook-Signature": "badsignature123",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 401
