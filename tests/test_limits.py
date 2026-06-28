"""Tests for generation quota enforcement.

Covers:
- Plan limits enforced per billing period.
- Atomic Redis increment via Lua (mocked).
- Postgres fallback on Redis failure.
- Correct limits per plan (Free=30, Start=100, Podyom=10000).
- GenerationLimitExceeded raised, not silent.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.limits.rate_limiter import (
    PLAN_LIMITS,
    GenerationLimitExceeded,
    GenerationRateLimiter,
)


@pytest.mark.asyncio
async def test_free_plan_limit_is_30(free_subscription: object) -> None:
    assert PLAN_LIMITS["free"] == 30


@pytest.mark.asyncio
async def test_start_plan_limit_is_100(active_subscription: object) -> None:
    assert PLAN_LIMITS["start"] == 100


@pytest.mark.asyncio
async def test_increment_within_limit_succeeds(
    mock_redis: MagicMock,
    db_session: object,
    sample_business: object,
    active_subscription: object,
) -> None:
    """Counter increments and returns new value when under limit."""
    mock_redis.eval = AsyncMock(return_value=5)
    limiter = GenerationRateLimiter(redis=mock_redis, session=db_session)
    count = await limiter.check_and_increment(sample_business.id, active_subscription)
    assert count == 5


@pytest.mark.asyncio
async def test_limit_exceeded_raises(
    mock_redis: MagicMock,
    db_session: object,
    sample_business: object,
    active_subscription: object,
) -> None:
    """Redis Lua returns -1 when limit is reached → GenerationLimitExceeded raised."""
    mock_redis.eval = AsyncMock(return_value=-1)
    mock_redis.get = AsyncMock(return_value=b"100")

    limiter = GenerationRateLimiter(redis=mock_redis, session=db_session)

    with pytest.raises(GenerationLimitExceeded) as exc_info:
        await limiter.check_and_increment(sample_business.id, active_subscription)

    exc = exc_info.value
    assert exc.plan == "start"
    assert exc.used == 100
    assert exc.limit == 100


@pytest.mark.asyncio
async def test_redis_failure_falls_back_to_postgres(
    mock_redis: MagicMock,
    db_session: object,
    sample_business: object,
    active_subscription: object,
) -> None:
    """When Redis eval raises, the limiter falls back to Postgres count query."""
    mock_redis.eval = AsyncMock(side_effect=ConnectionError("Redis down"))

    limiter = GenerationRateLimiter(redis=mock_redis, session=db_session)

    # With empty DB the postgres count returns 0, so count+1=1 (below limit)
    count = await limiter.check_and_increment(sample_business.id, active_subscription)
    assert count == 1


@pytest.mark.asyncio
async def test_get_usage_returns_correct_structure(
    mock_redis: MagicMock,
    db_session: object,
    sample_business: object,
    active_subscription: object,
) -> None:
    mock_redis.get = AsyncMock(return_value=b"42")
    limiter = GenerationRateLimiter(redis=mock_redis, session=db_session)
    usage = await limiter.get_usage(sample_business.id, active_subscription)

    assert usage["used"] == 42
    assert usage["limit"] == 100
    assert usage["remaining"] == 58


@pytest.mark.asyncio
async def test_podyom_soft_cap(
    mock_redis: MagicMock,
    db_session: object,
    sample_business: object,
    podyom_subscription: object,
) -> None:
    """Podyom plan has soft cap of 10000 — not hard blocked below."""
    mock_redis.eval = AsyncMock(return_value=9999)
    limiter = GenerationRateLimiter(redis=mock_redis, session=db_session)
    count = await limiter.check_and_increment(sample_business.id, podyom_subscription)
    assert count == 9999
