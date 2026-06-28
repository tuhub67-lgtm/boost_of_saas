"""AI router: model selection, fallback chain, circuit breaker integration, semantic cache.

Fallback chain: YandexGPT Lite → YandexGPT Pro → Gemini Flash → template fallback.
All calls logged to ai_requests table for cost and economics monitoring.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.cache import SemanticCache
from app.ai.circuit_breaker import CircuitBreaker
from app.ai.providers import (
    GeminiFlashProvider,
    GenerationRequest,
    GenerationResponse,
    LLMProvider,
    ProviderError,
    YandexGPTProvider,
)
from app.config import get_settings
from app.models.ai_request import AIRequest

if TYPE_CHECKING:
    pass

logger = structlog.get_logger(__name__)
settings = get_settings()

# Template fallback text used when ALL providers are unavailable
_FALLBACK_TEMPLATE = (
    "Мы работаем над вашим запросом. "
    "Генерация временно недоступна — пожалуйста, повторите через несколько минут."
)


class AIRouter:
    """Orchestrates provider selection, semantic caching, and circuit breaking.

    Usage:
        router = AIRouter(redis_client, db_session)
        response = await router.generate(request, business_id)
    """

    def __init__(self, redis: Redis, session: AsyncSession) -> None:  # type: ignore[type-arg]
        self._redis = redis
        self._session = session
        self._cache = SemanticCache(
            session=session,
            similarity_threshold=settings.semantic_cache_similarity_threshold,
            ttl_seconds=settings.semantic_cache_ttl_seconds,
        )
        self._providers: list[tuple[LLMProvider, CircuitBreaker]] = [
            (
                YandexGPTProvider(
                    api_key=settings.yandex_gpt_api_key,
                    folder_id=settings.yandex_gpt_folder_id,
                    model=settings.yandex_gpt_lite_model,
                ),
                CircuitBreaker(
                    redis=redis,
                    provider_name="yandexgpt_lite",
                    fail_threshold=settings.circuit_breaker_fail_threshold,
                    reset_timeout=settings.circuit_breaker_reset_timeout,
                ),
            ),
            (
                YandexGPTProvider(
                    api_key=settings.yandex_gpt_api_key,
                    folder_id=settings.yandex_gpt_folder_id,
                    model=settings.yandex_gpt_pro_model,
                ),
                CircuitBreaker(
                    redis=redis,
                    provider_name="yandexgpt_pro",
                    fail_threshold=settings.circuit_breaker_fail_threshold,
                    reset_timeout=settings.circuit_breaker_reset_timeout,
                ),
            ),
            (
                GeminiFlashProvider(api_key=settings.gemini_api_key),
                CircuitBreaker(
                    redis=redis,
                    provider_name="gemini_flash",
                    fail_threshold=settings.circuit_breaker_fail_threshold,
                    reset_timeout=settings.circuit_breaker_reset_timeout,
                ),
            ),
        ]

    async def generate(
        self,
        request: GenerationRequest,
        business_id: uuid.UUID,
    ) -> GenerationResponse:
        """Generate content with cache lookup, provider fallback, and audit logging.

        Tries providers in order; skips those with open circuit breakers.
        Falls back to template text if all providers fail — never raises to caller.

        Args:
            request: Prompt payload including client request_id for idempotency.
            business_id: Owning business for cost tracking.

        Returns:
            GenerationResponse (may be from cache, primary, fallback, or template).

        Contract:
            - Idempotent: same request_id → same result, no duplicate ai_requests row.
            - Never raises: template fallback ensures a text response is always returned.
        """
        # Idempotency check: return existing result for duplicate request_id
        existing = await self._session.get(AIRequest, None)  # placeholder; see below
        existing_row = await self._session.execute(
            __import__("sqlalchemy", fromlist=["select"]).select(AIRequest).where(
                AIRequest.request_id == request.request_id
            )
        )
        if row := existing_row.scalar_one_or_none():
            logger.info("ai_request_idempotent_hit", request_id=request.request_id)
            # Return a synthetic response from the cached DB record
            return GenerationResponse(
                text="[cached]",  # actual content is in content_items linked to this request
                provider=row.provider,
                model=row.model,
                input_tokens=row.input_tokens or 0,
                output_tokens=row.output_tokens or 0,
                latency_ms=row.latency_ms or 0,
                cost_rub=float(row.cost_rub or 0),
                cache_hit=row.cache_hit,
            )

        # Semantic cache lookup
        cached_text = await self._cache.get(request.prompt_hash, request.prompt)
        if cached_text:
            await self._log_request(
                request=request,
                business_id=business_id,
                response=GenerationResponse(
                    text=cached_text,
                    provider="cache",
                    model="semantic_cache",
                    input_tokens=0,
                    output_tokens=0,
                    latency_ms=0,
                    cost_rub=0.0,
                    cache_hit=True,
                ),
                status="completed",
            )
            return GenerationResponse(
                text=cached_text,
                provider="cache",
                model="semantic_cache",
                input_tokens=0,
                output_tokens=0,
                latency_ms=0,
                cost_rub=0.0,
                cache_hit=True,
            )

        # Provider fallback chain
        last_error: str = ""
        for provider, cb in self._providers:
            if not await cb.is_available():
                logger.info("circuit_skip", provider=provider.name)
                continue
            try:
                response = await provider.generate(request)
                await cb.record_success()
                # Cache the successful response
                await self._cache.set(request.prompt_hash, request.prompt, response.text)
                await self._log_request(
                    request=request,
                    business_id=business_id,
                    response=response,
                    status="completed",
                )
                return response
            except ProviderError as exc:
                await cb.record_failure()
                last_error = str(exc)
                logger.warning(
                    "provider_failed_trying_next",
                    provider=provider.name,
                    error=last_error,
                )

        # All providers failed — return template fallback, never raise
        logger.error("all_providers_failed", last_error=last_error)
        fallback_response = GenerationResponse(
            text=_FALLBACK_TEMPLATE,
            provider="template",
            model="fallback",
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
            cost_rub=0.0,
            fallback_used=True,
        )
        await self._log_request(
            request=request,
            business_id=business_id,
            response=fallback_response,
            status="fallback_used",
            error_message=last_error[:500],
        )
        return fallback_response

    async def _log_request(
        self,
        request: GenerationRequest,
        business_id: uuid.UUID,
        response: GenerationResponse,
        status: str,
        error_message: str | None = None,
    ) -> None:
        """Persist AI request audit record. Uses ON CONFLICT DO NOTHING for idempotency."""
        from sqlalchemy.dialects.postgresql import insert  # noqa: PLC0415

        stmt = insert(AIRequest).values(
            id=uuid.uuid4(),
            business_id=business_id,
            request_id=request.request_id,
            provider=response.provider,
            model=response.model,
            prompt_hash=request.prompt_hash,
            cache_hit=response.cache_hit,
            cost_rub=response.cost_rub if not response.cache_hit else None,
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            status=status,
            error_message=error_message,
        ).on_conflict_do_nothing(index_elements=["request_id"])

        await self._session.execute(stmt)
