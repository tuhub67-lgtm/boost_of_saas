"""Content item model — generated post or image prompt awaiting publication."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Enum, ForeignKey, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.ai_request import AIRequest
    from app.models.business import Business
    from app.models.publication import Publication


class ContentItem(Base):
    """AI-generated content piece: post body, image prompt, metadata."""

    __tablename__ = "content_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    business_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("businesses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    generated_by_ai_request_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_requests.id", ondelete="SET NULL"),
        # SET NULL: audit trail of source request is preferred; content survives request deletion
        nullable=True,
        index=True,
    )
    content_type: Mapped[str] = mapped_column(
        Enum("post", "story", "image_prompt", "digest", name="content_type_enum"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        Enum("draft", "ready", "scheduled", "published", "failed", name="content_status_enum"),
        nullable=False,
        default="draft",
    )
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)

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
    business: Mapped["Business"] = relationship("Business", back_populates="content_items")
    ai_request: Mapped["AIRequest | None"] = relationship(
        "AIRequest", back_populates="content_items"
    )
    publications: Mapped[list["Publication"]] = relationship(
        "Publication", back_populates="content_item", cascade="all, delete-orphan"
    )
