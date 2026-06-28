"""Pydantic v2 schemas for payment webhook payloads."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


class YooKassaAmount(BaseModel):
    value: Decimal
    currency: str = "RUB"


class YooKassaPaymentObject(BaseModel):
    id: str
    status: Literal["pending", "waiting_for_capture", "succeeded", "canceled"]
    amount: YooKassaAmount
    paid: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
    description: str = ""


class YooKassaWebhookEvent(BaseModel):
    """YooKassa webhook notification payload."""

    type: str  # e.g. "notification"
    event: str  # e.g. "payment.succeeded", "payment.canceled"
    object: YooKassaPaymentObject


class CloudPaymentsWebhookEvent(BaseModel):
    """CloudPayments webhook (Pay notification) payload."""

    TransactionId: int
    Amount: Decimal
    Currency: str = "RUB"
    Status: str  # "Completed" | "Declined" | "Refunded"
    InvoiceId: str = ""  # maps to our idempotency_key
    AccountId: str = ""  # maps to our business_id
    Data: str = ""       # JSON-encoded metadata


class PaymentWebhookResult(BaseModel):
    """Internal result returned from webhook processing."""

    idempotency_key: str
    provider: str
    status: str
    amount: Decimal
    external_payment_id: str
    subscription_id: str | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)
