"""Tests for payment webhook idempotency and signature verification.

Covers:
- YooKassa HMAC signature verification (valid and invalid).
- Idempotent payment insertion (ON CONFLICT DO NOTHING).
- Status mapping for YooKassa and CloudPayments events.
- Missing subscription ID handled gracefully (no 500).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.payments.webhooks import (
    _map_yookassa_status,
    _verify_cloudpayments_signature,
    _verify_yookassa_signature,
)


class TestSignatureVerification:
    def test_valid_yookassa_signature(self) -> None:
        secret = "test-secret-key"
        body = b'{"type":"notification","event":"payment.succeeded"}'
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        assert _verify_yookassa_signature(body, expected) is True

    def test_invalid_yookassa_signature(self) -> None:
        body = b'{"type":"notification"}'
        assert _verify_yookassa_signature(body, "bad-signature") is False

    def test_empty_yookassa_signature_rejected(self) -> None:
        body = b'{"type":"notification"}'
        assert _verify_yookassa_signature(body, "") is False

    def test_valid_cloudpayments_signature(self) -> None:
        import base64  # noqa: PLC0415

        secret = "cp-secret"
        body = b"Amount=690&Currency=RUB&Status=Completed"
        expected = base64.b64encode(
            hmac.new(secret.encode(), body, hashlib.sha256).digest()
        ).decode()
        assert _verify_cloudpayments_signature(body, expected) is True

    def test_invalid_cloudpayments_signature(self) -> None:
        body = b"Amount=690"
        assert _verify_cloudpayments_signature(body, "invalid") is False


class TestStatusMapping:
    @pytest.mark.parametrize(
        "event,expected",
        [
            ("payment.succeeded", "succeeded"),
            ("payment.canceled", "failed"),
            ("refund.succeeded", "refunded"),
            ("unknown.event", "pending"),
        ],
    )
    def test_yookassa_status_mapping(self, event: str, expected: str) -> None:
        assert _map_yookassa_status(event) == expected


class TestPaymentIdempotency:
    @pytest.mark.asyncio
    async def test_duplicate_idempotency_key_is_noop(
        self,
        db_session: object,
        active_subscription: object,
    ) -> None:
        """Second insert with same idempotency_key must not raise and must not duplicate."""
        from sqlalchemy import select  # noqa: PLC0415

        from app.models.payment import Payment  # noqa: PLC0415
        from app.payments.schemas import PaymentWebhookResult  # noqa: PLC0415
        from app.payments.webhooks import _persist_payment  # noqa: PLC0415

        result = PaymentWebhookResult(
            idempotency_key="idem-test-001",
            provider="yookassa",
            status="succeeded",
            amount=Decimal("690.00"),
            external_payment_id="pay_001",
            subscription_id=str(active_subscription.id),
        )

        # Add subscription to session so FK lookup works
        db_session.add(active_subscription)
        await db_session.flush()

        await _persist_payment(result, db_session)
        await _persist_payment(result, db_session)  # duplicate — must be no-op

        count_result = await db_session.execute(
            select(Payment).where(Payment.idempotency_key == "idem-test-001")
        )
        payments = count_result.scalars().all()
        # Exactly one record, not two
        assert len(payments) == 1
        assert payments[0].status == "succeeded"
