"""Generation quota enforcement and sliding-window API rate limiting.

Generation counters: Redis INCR + TTL (billing period expiry).
Fallback to Postgres on Redis failure to ensure limits are never bypassed.
Limit exceeded → raises GenerationLimitExceeded (→ HTTP 402/429).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import structlog
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.ai_request import AIRequest
from app.models.subscription import Subscription

logger = structlog.get_logger(__name__)
settings = get_settings()

_GEN_COUNTER_PREFIX = "gen_limit:"
_RATE_LIMIT_PREFIX = "rate:"


class GenerationLimitExceeded(Exception):
    """Raised when a business has exhausted its monthly generation quota."""

    def __init__(self, plan: str, used: int, limit: int) -> None:
        super().__init__(f"Generation limit exceeded: {used}/{limit} on plan '{plan}'")
        self.plan = plan
        self.used = used
        self.limit = limit


PLAN_LIMITS: dict[str, int] = {
    "free": settings.free_plan_generations,
    "start": settings.start_plan_generations,
    "podyom": settings.podyom_soft_cap_generations,
}


class GenerationRateLimiter:
    """Atomic generation counter per business per billing period.

    Primary store: Redis INCR with TTL set to billing period end.
    Fallback: Postgres COUNT query when Redis is unavailable.
    """

    def __init__(self, redis: Redis, session: AsyncSession) -> None:  # type: ignore[type-arg]
        self._redis = redis
        self._session = session

    def _counter_key(self, business_id: uuid.UUID, period_start: datetime) -> str:
        month_str = period_start.strftime("%Y%m")
        return f"{_GEN_COUNTER_PREFIX}{business_id}:{month_str}"

    async def check_and_increment(
        self,
        business_id: uuid.UUID,
        subscription: Subscription,
    ) -> int:
        """Atomically check quota and increment counter if within limit.

        Args:
            business_id: Business consuming the generation.
            subscription: Active subscription record (determines plan + period).

        Returns:
            Current usage count after increment.

        Raises:
            GenerationLimitExceeded: If the business has hit its plan quota.
        """
        plan = subscription.plan
        limit = PLAN_LIMITS.get(plan, settings.free_plan_generations)
        period_start = subscription.current_period_start

        try:
            count = await self._redis_check_and_increment(
                business_id, period_start, subscription.current_period_end, limit, plan
            )
        except Exception as exc:
            logger.warning(
                "redis_rate_limit_fallback",
                error=str(exc),
                business_id=str(business_id),
            )
            count = await self._postgres_check_and_increment(
                business_id, period_start, limit, plan
            )

        logger.info(
            "generation_quota_used",
            business_id=str(business_id),
            plan=plan,
            used=count,
            limit=limit,
        )
        return count

    async def _redis_check_and_increment(
        self,
        business_id: uuid.UUID,
        period_start: datetime,
        period_end: datetime,
        limit: int,
        plan: str,
    ) -> int:
        """Atomic Redis INCR with TTL guard.

        Uses a Lua script to check-and-increment atomically:
        - If current value >= limit: raises GenerationLimitExceeded without incrementing.
        - Otherwise: increments and returns new value.
        """
        key = self._counter_key(business_id, period_start)
        ttl = max(int((period_end - datetime.now(timezone.utc)).total_seconds()), 1)

        # Lua: atomic check-and-increment
        lua_script = """
        local current = redis.call('GET', KEYS[1])
        local count = current and tonumber(current) or 0
        if count >= tonumber(ARGV[1]) then
            return -1
        end
        local new_val = redis.call('INCR', KEYS[1])
        redis.call('EXPIRE', KEYS[1], ARGV[2])
        return new_val
        """
        result = await self._redis.eval(lua_script, 1, key, str(limit), str(ttl))  # type: ignore[misc]

        if result == -1:
            current = await self._redis.get(key)
            used = int(current or 0)
            raise GenerationLimitExceeded(plan=plan, used=used, limit=limit)

        return int(result)

    async def _postgres_check_and_increment(
        self,
        business_id: uuid.UUID,
        period_start: datetime,
        limit: int,
        plan: str,
    ) -> int:
        """Postgres fallback: count completed requests in current billing period."""
        result = await self._session.execute(
            select(func.count()).where(
                AIRequest.business_id == business_id,
                AIRequest.created_at >= period_start,
                AIRequest.status == "completed",
            )
        )
        count = result.scalar_one() or 0
        if count >= limit:
            raise GenerationLimitExceeded(plan=plan, used=count, limit=limit)
        # Increment is deferred — the ai_requests insert will increment the real count
        return count + 1

    async def get_usage(
        self,
        business_id: uuid.UUID,
        subscription: Subscription,
    ) -> dict[str, int]:
        """Return current usage and limit without modifying counter.

        Args:
            business_id: Target business.
            subscription: Active subscription for plan/period context.

        Returns:
            Dict with 'used', 'limit', and 'remaining' keys.
        """
        plan = subscription.plan
        limit = PLAN_LIMITS.get(plan, settings.free_plan_generations)
        key = self._counter_key(business_id, subscription.current_period_start)

        try:
            raw = await self._redis.get(key)
            used = int(raw or 0)
        except Exception:
            result = await self._session.execute(
                select(func.count()).where(
                    AIRequest.business_id == business_id,
                    AIRequest.created_at >= subscription.current_period_start,
                    AIRequest.status == "completed",
                )
            )
            used = result.scalar_one() or 0

        return {"used": used, "limit": limit, "remaining": max(0, limit - used)}


class SlidingWindowRateLimiter:
    """IP/token-level sliding window rate limiter to prevent API abuse."""

    def __init__(self, redis: Redis) -> None:  # type: ignore[type-arg]
        self._redis = redis

    async def is_allowed(
        self,
        identifier: str,
        max_requests: int = 60,
        window_seconds: int = 60,
    ) -> tuple[bool, int]:
        """Check if identifier is within rate limit using sliding window algorithm.

        Args:
            identifier: IP address or user token.
            max_requests: Maximum requests allowed in the window.
            window_seconds: Window size in seconds.

        Returns:
            Tuple of (is_allowed: bool, current_count: int).
        """
        import time  # noqa: PLC0415

        key = f"{_RATE_LIMIT_PREFIX}{identifier}"
        now = time.time()
        window_start = now - window_seconds

        pipe = self._redis.pipeline()
        pipe.zremrangebyscore(key, "-inf", window_start)  # remove expired entries
        pipe.zadd(key, {str(now): now})                   # add current request
        pipe.zcard(key)                                     # count in window
        pipe.expire(key, window_seconds)
        results = await pipe.execute()

        count = int(results[2])
        return count <= max_requests, count
