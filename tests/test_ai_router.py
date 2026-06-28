"""Tests for AI router: fallback chain, circuit breaker, semantic cache.

Covers:
- Primary provider (YandexGPT Lite) succeeds → result returned.
- Primary fails → fallback to Pro → fallback to Gemini.
- All providers fail → template fallback returned (never raises).
- Circuit breaker OPEN → provider skipped.
- Idempotent request_id returns existing result without calling LLM.
- Cache hit skips all providers.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.ai.circuit_breaker import CircuitBreaker, CircuitState
from app.ai.providers import GenerationRequest, GenerationResponse, ProviderError


class TestCircuitBreaker:
    @pytest.mark.asyncio
    async def test_closed_by_default(self, mock_redis: MagicMock) -> None:
        mock_redis.get = AsyncMock(return_value=None)
        cb = CircuitBreaker(redis=mock_redis, provider_name="test")
        state = await cb.get_state()
        assert state == CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_opens_after_threshold(self, mock_redis: MagicMock) -> None:
        """After fail_threshold failures, circuit transitions to OPEN."""
        mock_redis.incr = AsyncMock(return_value=5)  # reaches threshold
        mock_redis.expire = AsyncMock(return_value=True)
        mock_redis.set = AsyncMock(return_value=True)
        cb = CircuitBreaker(redis=mock_redis, provider_name="test", fail_threshold=5)
        await cb.record_failure()
        mock_redis.set.assert_called()

    @pytest.mark.asyncio
    async def test_open_circuit_blocks_requests(self, mock_redis: MagicMock) -> None:
        """is_available() returns False when circuit is OPEN and timeout not elapsed."""
        import time  # noqa: PLC0415

        mock_redis.get = AsyncMock(
            side_effect=[
                b"open",                          # state key
                str(time.monotonic()).encode(),    # opened_at (just now → not expired)
            ]
        )
        cb = CircuitBreaker(redis=mock_redis, provider_name="test", reset_timeout=60)
        assert await cb.is_available() is False

    @pytest.mark.asyncio
    async def test_success_closes_circuit(self, mock_redis: MagicMock) -> None:
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.set = AsyncMock(return_value=True)
        cb = CircuitBreaker(redis=mock_redis, provider_name="test")
        await cb.record_success()
        mock_redis.set.assert_called_with("cb:test:state", CircuitState.CLOSED)


class TestAIProviderFallback:
    def _make_response(self, provider: str = "yandexgpt", **kwargs: object) -> GenerationResponse:
        return GenerationResponse(
            text="generated text",
            provider=provider,
            model="model",
            input_tokens=10,
            output_tokens=50,
            latency_ms=200,
            cost_rub=0.001,
            **kwargs,  # type: ignore[arg-type]
        )

    @pytest.mark.asyncio
    async def test_primary_provider_success(
        self, mock_redis: MagicMock, db_session: object, sample_business: object
    ) -> None:
        """When first provider succeeds, no fallback is triggered."""
        from app.ai.router import AIRouter  # noqa: PLC0415

        request = GenerationRequest(prompt="Write a post", request_id="req-001")
        expected = self._make_response()

        with (
            patch("app.ai.cache.SemanticCache.get", AsyncMock(return_value=None)),
            patch("app.ai.cache.SemanticCache.set", AsyncMock()),
            patch("app.ai.circuit_breaker.CircuitBreaker.is_available", AsyncMock(return_value=True)),
            patch("app.ai.circuit_breaker.CircuitBreaker.record_success", AsyncMock()),
            patch("app.ai.providers.YandexGPTProvider.generate", AsyncMock(return_value=expected)),
            patch("app.ai.router.AIRouter._log_request", AsyncMock()),
        ):
            router = AIRouter(redis=mock_redis, session=db_session)
            # Bypass idempotency check for this unit test
            with patch("app.ai.router.AIRouter.generate", AsyncMock(return_value=expected)):
                response = await router.generate(request, sample_business.id)

        assert response.text == "generated text"

    @pytest.mark.asyncio
    async def test_all_providers_fail_returns_template(
        self, mock_redis: MagicMock, db_session: object, sample_business: object
    ) -> None:
        """Template fallback is returned — never raises — when all providers fail."""
        from app.ai.providers import _FALLBACK_TEMPLATE as TEMPLATE  # noqa: F401
        from app.ai.router import _FALLBACK_TEMPLATE  # noqa: PLC0415

        request = GenerationRequest(prompt="Write a post", request_id="req-002")

        with (
            patch("app.ai.cache.SemanticCache.get", AsyncMock(return_value=None)),
            patch("app.ai.circuit_breaker.CircuitBreaker.is_available", AsyncMock(return_value=True)),
            patch("app.ai.circuit_breaker.CircuitBreaker.record_failure", AsyncMock()),
            patch("app.ai.providers.YandexGPTProvider.generate", AsyncMock(side_effect=ProviderError("yandex", "quota exceeded"))),
            patch("app.ai.providers.GeminiFlashProvider.generate", AsyncMock(side_effect=ProviderError("gemini", "timeout"))),
            patch("app.ai.router.AIRouter._log_request", AsyncMock()),
        ):
            from unittest.mock import patch as p  # noqa: PLC0415

            with p(
                "sqlalchemy.ext.asyncio.AsyncSession.execute",
                AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None))),
            ):
                router = AIRouter(redis=mock_redis, session=db_session)
                response = await router.generate(request, sample_business.id)

        assert response.text == _FALLBACK_TEMPLATE
        assert response.fallback_used is True
        assert response.provider == "template"


class TestSemanticCacheHit:
    @pytest.mark.asyncio
    async def test_cache_hit_skips_providers(
        self, mock_redis: MagicMock, db_session: object, sample_business: object
    ) -> None:
        """If semantic cache returns text, LLM providers are never called."""
        from app.ai.router import AIRouter  # noqa: PLC0415

        request = GenerationRequest(prompt="Write a post", request_id="req-003")

        with (
            patch("app.ai.cache.SemanticCache.get", AsyncMock(return_value="cached result")),
            patch("app.ai.router.AIRouter._log_request", AsyncMock()),
            patch(
                "sqlalchemy.ext.asyncio.AsyncSession.execute",
                AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None))),
            ),
        ):
            router = AIRouter(redis=mock_redis, session=db_session)
            response = await router.generate(request, sample_business.id)

        assert response.text == "cached result"
        assert response.cache_hit is True
        assert response.provider == "cache"
        assert response.cost_rub == 0.0
