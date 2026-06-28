"""Business account owned by a user. Core entity for content generation and posting."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.ai_request import AIRequest
    from app.models.analytics import AnalyticsEvent
    from app.models.content import ContentItem
    from app.models.subscription import Subscription
    from app.models.user import User


class Business(Base):
    """Business profile: niche, tone of voice, linked social channels."""

    __tablename__ = "businesses"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        # CASCADE: deleting a user removes all their businesses
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    niche: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tone_of_voice: Mapped[str | None] = mapped_column(Text, nullable=True)
    # {"telegram": "@handle", "vk": "clubXXX"} — max channels per plan enforced in API
    channel_links: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, nullable=False
    )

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
    user: Mapped["User"] = relationship("User", back_populates="businesses")
    subscriptions: Mapped[list["Subscription"]] = relationship(
        "Subscription", back_populates="business", cascade="all, delete-orphan"
    )
    content_items: Mapped[list["ContentItem"]] = relationship(
        "ContentItem", back_populates="business", cascade="all, delete-orphan"
    )
    analytics_events: Mapped[list["AnalyticsEvent"]] = relationship(
        "AnalyticsEvent", back_populates="business", cascade="all, delete-orphan"
    )
    ai_requests: Mapped[list["AIRequest"]] = relationship(
        "AIRequest", back_populates="business", cascade="all, delete-orphan"
    )
