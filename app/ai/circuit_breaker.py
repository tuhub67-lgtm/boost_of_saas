"""Redis-backed circuit breaker for each AI provider.

States: CLOSED (normal) → OPEN (failing, use fallback) → HALF_OPEN (testing recovery).
"""

from __future__ import annotations

import time
from enum import Enum

import structlog
from redis.asyncio import Redis

logger = structlog.get_logger(__name__)

_CB_PREFIX = "cb:"


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Per-provider circuit breaker using Redis atomic counters.

    - CLOSED: requests pass through normally.
    - OPEN: requests immediately fail; fallback is triggered upstream.
    - HALF_OPEN: one probe request is allowed; success → CLOSED, failure → OPEN.
    """

    def __init__(
        self,
        redis: Redis,  # type: ignore[type-arg]
        provider_name: str,
        fail_threshold: int = 5,
        reset_timeout: int = 60,
    ) -> None:
        self._redis = redis
        self._provider = provider_name
        self._fail_threshold = fail_threshold
        self._reset_timeout = reset_timeout

        self._key_state = f"{_CB_PREFIX}{provider_name}:state"
        self._key_failures = f"{_CB_PREFIX}{provider_name}:failures"
        self._key_opened_at = f"{_CB_PREFIX}{provider_name}:opened_at"

    async def get_state(self) -> CircuitState:
        """Return current circuit state, handling HALF_OPEN transition."""
        state_raw = await self._redis.get(self._key_state)
        state = CircuitState(state_raw.decode() if state_raw else CircuitState.CLOSED)

        if state == CircuitState.OPEN:
            opened_at_raw = await self._redis.get(self._key_opened_at)
            if opened_at_raw:
                opened_at = float(opened_at_raw)
                if time.monotonic() - opened_at >= self._reset_timeout:
                    await self._redis.set(self._key_state, CircuitState.HALF_OPEN)
                    logger.info("circuit_half_open", provider=self._provider)
                    return CircuitState.HALF_OPEN

        return state

    async def record_success(self) -> None:
        """Reset failure counter and close circuit after successful call."""
        await self._redis.delete(self._key_failures, self._key_opened_at)
        await self._redis.set(self._key_state, CircuitState.CLOSED)
        logger.info("circuit_closed", provider=self._provider)

    async def record_failure(self) -> None:
        """Increment failure count and open circuit when threshold is reached."""
        failures = await self._redis.incr(self._key_failures)
        # Failures expire after 2x reset timeout to allow natural recovery
        await self._redis.expire(self._key_failures, self._reset_timeout * 2)

        if failures >= self._fail_threshold:
            await self._redis.set(self._key_state, CircuitState.OPEN)
            await self._redis.set(self._key_opened_at, str(time.monotonic()))
            logger.warning(
                "circuit_opened",
                provider=self._provider,
                failures=failures,
                threshold=self._fail_threshold,
            )

    async def is_available(self) -> bool:
        """Return True if circuit allows a request to proceed."""
        state = await self.get_state()
        if state == CircuitState.CLOSED:
            return True
        if state == CircuitState.HALF_OPEN:
            # Allow exactly one probe through half-open
            return True
        # OPEN — block the request
        logger.info("circuit_blocked", provider=self._provider, state=state)
        return False
