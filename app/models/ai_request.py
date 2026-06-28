"""AI request log. Partitioned by month in production (see migration).

Tracks cost_rub and cache_hit for unit economics monitoring (target ≤0.02 ₽/req).
request_id UNIQUE enforces client-side idempotency — retries don't burn generation quota.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.business import Business
    from app.models.content import ContentItem


class AIRequest(Base):
    """Audit log for every AI call. Used for cost control, caching, and LTV analytics."""

    __tablename__ = "ai_requests"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    business_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("businesses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Client-supplied idempotency key — retry with same request_id is a no-op
    request_id: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # Tracks unit economics: goal ≤0.02 ₽ average after cache/routing
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cost_rub: Mapped[Any] = mapped_column(
        Numeric(precision=10, scale=4), nullable=True
        # NUMERIC for exact cost accounting; NULL on cache hit (no provider call)
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="completed"
        # "completed" | "failed" | "fallback_used"
    )
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    # Relationships
    business: Mapped["Business"] = relationship("Business", back_populates="ai_requests")
    content_items: Mapped[list["ContentItem"]] = relationship(
        "ContentItem", back_populates="ai_request"
    )
