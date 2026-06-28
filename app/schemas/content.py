"""Content generation request/response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ContentGenerateRequest(BaseModel):
    """Request body for AI content generation."""

    request_id: str = Field(
        description="Client-supplied idempotency key. Retries with same ID are no-ops.",
        min_length=8,
        max_length=255,
    )
    prompt: str = Field(min_length=10, max_length=4000)
    system_prompt: str = Field(default="", max_length=2000)
    content_type: Literal["post", "story", "image_prompt", "digest"] = "post"
    max_tokens: int = Field(default=1000, ge=50, le=4000)
    temperature: float = Field(default=0.75, ge=0.0, le=1.0)


class ContentItemResponse(BaseModel):
    """Content item as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_id: uuid.UUID
    content_type: str
    status: str
    body: str | None
    image_prompt: str | None
    image_url: str | None
    created_at: datetime
    updated_at: datetime


class ContentGenerateResponse(BaseModel):
    """Response after content generation task is enqueued."""

    task_id: str
    request_id: str
    status: str = "queued"
    message: str = "Generation task enqueued. Poll /content/{task_id} for result."
