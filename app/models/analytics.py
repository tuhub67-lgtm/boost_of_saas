"""Analytics events. Partitioned by month in production (see migration).

Supports cohort LTV, churn, ROMI calculations per system requirements §2.3.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.business import Business


class AnalyticsEvent(Base):
    """Immutable event log. Partitioned by occurred_at month in production."""

    __tablename__ = "analytics_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    business_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("businesses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # e.g. "content_generated", "post_published", "subscription_upgraded", "reach_fetched"
    event_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    # occurred_at is the partition key — use explicit timestamps, not server_default,
    # so backfill and event-time ingestion work correctly
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True, default=func.now()
    )

    # Relationships
    business: Mapped["Business"] = relationship("Business", back_populates="analytics_events")
