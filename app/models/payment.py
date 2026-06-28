"""Payment model with idempotency_key UNIQUE constraint.

Idempotency is enforced at DB level — duplicate webhooks are no-ops.
All monetary values use NUMERIC, never FLOAT (exact decimal arithmetic).
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, Enum, ForeignKey, Numeric, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.subscription import Subscription


class Payment(Base):
    """Payment record. idempotency_key UNIQUE prevents double-processing."""

    __tablename__ = "payments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("subscriptions.id", ondelete="RESTRICT"),
        # RESTRICT: payments must not be silently deleted when subscription is removed;
        # financial records require explicit audit-safe deletion
        nullable=False,
        index=True,
    )
    # UNIQUE — DB-level idempotency for webhook deduplication
    idempotency_key: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    amount: Mapped[Any] = mapped_column(
        Numeric(precision=12, scale=2), nullable=False
        # NUMERIC not FLOAT — exact decimal for financial data
    )
    currency: Mapped[str] = mapped_column(String(3), default="RUB", nullable=False)
    provider: Mapped[str] = mapped_column(
        Enum("yookassa", "sbp", "cloudpayments", name="payment_provider_enum"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        Enum("pending", "succeeded", "failed", "refunded", name="payment_status_enum"),
        nullable=False,
        default="pending",
    )
    # Raw webhook payload preserved for audit and debugging
    webhook_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    external_payment_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    subscription: Mapped["Subscription"] = relationship(
        "Subscription", back_populates="payments"
    )
