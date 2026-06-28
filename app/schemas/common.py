"""Shared Pydantic v2 schemas used across multiple API modules."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")


class APIResponse(BaseModel, Generic[T]):
    """Standard envelope for all API responses."""

    data: T
    request_id: str | None = None


class PaginatedResponse(BaseModel, Generic[T]):
    """Paginated list response."""

    items: list[T]
    total: int
    page: int
    page_size: int


class ErrorDetail(BaseModel):
    """RFC 7807-compatible error detail."""

    code: str
    message: str
    details: dict[str, object] | None = None


class GenerationUsageResponse(BaseModel):
    """Current generation quota usage for a business."""

    model_config = ConfigDict(from_attributes=True)

    used: int
    limit: int
    remaining: int
    plan: str
    period_end: datetime
